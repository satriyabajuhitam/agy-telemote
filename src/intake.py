"""Deep intake module consolidating file persistence, security boundaries, and prompt synthesis.

Anchors uploads under PROJECT_DIR/.gateway/uploads/ per ADR-0003, ADR-0004, and ADR-0006.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from pathlib import Path
import time
from typing import Any, Awaitable, Callable, Optional, Set

from . import config, stt

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class IngestedPrompt:
    """Immutable prompt payload yielded by MessageIntake for Topic Queue enqueuing."""

    chat_id: int
    thread_id: int
    user_message_id: Optional[int]
    prompt: str
    files: tuple[Path, ...]
    status_msg_id: Optional[int] = None


class PathTraversalError(ValueError):
    """Raised when an uploaded file path attempts to escape uploads_dir."""


class UploadStorage:
    """Manages file persistence, collision deduplication, and traversal safety under uploads_dir."""

    def __init__(self, uploads_dir: Path) -> None:
        self.uploads_dir = Path(uploads_dir).resolve()
        self._ensure_storage_dir()

    def _ensure_storage_dir(self) -> None:
        """Ensures uploads directory and automated .gitignore exist."""
        self.uploads_dir.mkdir(parents=True, exist_ok=True)
        gitignore_path = self.uploads_dir / ".gitignore"
        if not gitignore_path.exists():
            gitignore_path.write_text("*\n!.gitignore\n", encoding="utf-8")

    def resolve_safe_path(
        self,
        raw_filename: Optional[str],
        file_id: str,
        existing_in_batch: Optional[Set[Path]] = None,
    ) -> Path:
        """Validates path traversal safety and deduplicates filename collisions.

        Raises PathTraversalError if the path escapes uploads_dir.
        """
        if raw_filename is not None and str(raw_filename).strip():
            raw_str = str(raw_filename).strip()
            if "\x00" in raw_str:
                raise PathTraversalError("Null byte in filename.")

            raw_path = Path(raw_str)
            if raw_path.is_absolute() or ".." in raw_path.parts:
                raise PathTraversalError(f"Path traversal detected in filename: {raw_filename}")

            test_path = (self.uploads_dir / raw_str).resolve()
            if not test_path.is_relative_to(self.uploads_dir):
                raise PathTraversalError(f"Path traversal detected: {raw_filename}")

            safe_name = raw_path.name
            if not safe_name or safe_name in (".", ".."):
                raise PathTraversalError(f"Invalid filename: {raw_filename}")
        else:
            safe_name = f"doc_{file_id}.bin"

        candidate = (self.uploads_dir / safe_name).resolve()
        if not candidate.is_relative_to(self.uploads_dir):
            raise PathTraversalError(f"Candidate escapes uploads_dir: {safe_name}")

        in_batch = existing_in_batch or set()
        if candidate.exists() or (candidate in in_batch):
            p = Path(safe_name)
            stem = p.stem
            suffix = p.suffix
            short_id = file_id[:8] if file_id else "dup"
            dedup_name = f"{stem}_{short_id}{suffix}"
            candidate = (self.uploads_dir / dedup_name).resolve()

            counter = 1
            while candidate.exists() or (candidate in in_batch):
                candidate = (self.uploads_dir / f"{stem}_{short_id}_{counter}{suffix}").resolve()
                counter += 1

        return candidate

    def get_photo_path(self, file_id: str) -> Path:
        """Returns deterministic path for photos: uploads_dir / f"photo_{file_id}.jpg"."""
        path = (self.uploads_dir / f"photo_{file_id}.jpg").resolve()
        if not path.is_relative_to(self.uploads_dir):
            raise PathTraversalError(f"Photo path escapes uploads_dir: {file_id}")
        return path

    def get_voice_path(self, file_id: str) -> Path:
        """Returns deterministic path for temporary voice notes: uploads_dir / f"voice_{file_id}.oga"."""
        path = (self.uploads_dir / f"voice_{file_id}.oga").resolve()
        if not path.is_relative_to(self.uploads_dir):
            raise PathTraversalError(f"Voice path escapes uploads_dir: {file_id}")
        return path

    def prune_if_empty(self, path: Path) -> bool:
        """Checks if a stored file is 0 bytes. If so, unlinks it and returns True.

        Returns False if file does not exist or is non-empty.
        """
        if path.exists() and path.is_file() and path.stat().st_size == 0:
            try:
                path.unlink()
            except OSError:
                pass
            return True
        return False


def normalize_command(text: str) -> str:
    """Normalizes Telegram bot slash commands to Antigravity CLI format.

    - /grill_me -> /grill-me
    - /teamwork -> /teamwork-preview
    """
    if not text:
        return text
    stripped = text.strip()
    if (
        stripped == "/grill_me"
        or stripped.startswith("/grill_me ")
        or stripped.startswith("/grill_me@")
    ):
        return "/grill-me" + stripped[len("/grill_me") :]
    if (
        stripped == "/teamwork"
        or stripped.startswith("/teamwork ")
        or stripped.startswith("/teamwork@")
    ):
        return "/teamwork-preview" + stripped[len("/teamwork") :]
    return stripped


class MessageIntake:
    """Deep module consolidating media group debouncing, file safety, voice transcription, and prompt intake."""

    def __init__(
        self,
        uploads_dir: Path,
        on_ingested: Callable[[IngestedPrompt], Awaitable[None]],
        transcriber: Optional[Callable[[Path], Awaitable[str]]] = None,
        debounce_window: float = 0.6,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
        enable_voice: Optional[bool] = None,
    ) -> None:
        self.uploads_dir = Path(uploads_dir).resolve()
        self.storage = UploadStorage(self.uploads_dir)
        self.on_ingested = on_ingested
        self.transcriber = transcriber
        self.debounce_window = debounce_window
        self.sleep_fn = sleep_fn
        self.clock_fn = clock_fn
        self.enable_voice = enable_voice

    async def _safe_invoke(self, target: Any, method_name: str, *args: Any, **kwargs: Any) -> Any:
        """Best-effort invoke of a method on target, handling async/sync and swallowing errors."""
        if not target:
            return None
        fn = getattr(target, method_name, None)
        if callable(fn):
            try:
                res = fn(*args, **kwargs)
                if asyncio.iscoroutine(res) or hasattr(res, "__await__"):
                    return await res
                return res
            except Exception:
                try:
                    res = fn(*args)
                    if asyncio.iscoroutine(res) or hasattr(res, "__await__"):
                        return await res
                    return res
                except Exception:
                    return None
        return None

    async def _safe_reply_text(self, message: Any, text: str, **kwargs: Any) -> Any:
        """Best-effort reply to a message, returning the created status message or None."""
        return await self._safe_invoke(message, "reply_text", text, **kwargs)

    async def _safe_edit_text(self, status_msg: Any, text: str, **kwargs: Any) -> Any:
        """Best-effort edit of a status message."""
        return await self._safe_invoke(status_msg, "edit_text", text, **kwargs)

    async def _download_and_dispatch_single(
        self,
        file_id: str,
        target_path: Path,
        item_type: str,
        caption_raw: Optional[str],
        chat_id: int,
        thread_id: int,
        user_message_id: Optional[int],
        tg_bot: Any,
    ) -> None:
        if not tg_bot:
            logger.error("No bot available to download %s %s", item_type, file_id)
            return

        file = await tg_bot.get_file(file_id)
        await file.download_to_drive(custom_path=target_path)

        if self.storage.prune_if_empty(target_path):
            logger.warning("Rejected/pruned 0-byte %s: %s", item_type, target_path)
            return

        caption = normalize_command((caption_raw or "").strip())
        prompt = f"User uploaded {item_type} to '{target_path}'. Caption: {caption}".strip()

        ingested = IngestedPrompt(
            chat_id=chat_id,
            thread_id=thread_id,
            user_message_id=user_message_id,
            prompt=prompt,
            files=(target_path,),
        )
        await self.on_ingested(ingested)

    async def handle_message(self, message: Any, bot: Any) -> None:
        """Main entry point for incoming Telegram messages.

        Processes text, single documents/photos, voice notes, and media groups.
        Dispatches completed IngestedPrompt to on_ingested.
        """
        if not message:
            return

        chat_id = getattr(message, "chat_id", None)
        if chat_id is None and hasattr(message, "chat") and message.chat:
            chat_id = getattr(message.chat, "id", 0)
        elif chat_id is None:
            chat_id = 0

        thread_id = getattr(message, "message_thread_id", None) or 0
        user_message_id = getattr(message, "message_id", None)
        tg_bot = bot or getattr(message, "get_bot", lambda: None)() or getattr(message, "bot", None)

        # 1. Media groups (albums) - handled in ticket 03
        if getattr(message, "media_group_id", None):
            return

        # 2. Voice Note
        if getattr(message, "voice", None):
            is_voice_enabled = (
                self.enable_voice
                if self.enable_voice is not None
                else getattr(config, "ENABLE_VOICE", True)
            )
            if not is_voice_enabled:
                await self._safe_reply_text(
                    message,
                    "⚠️ Fitur Voice Note dinonaktifkan untuk agent ini (ENABLE_VOICE=false). Silakan kirim pesan teks.",
                )
                return

            voice = message.voice
            voice_file_id = getattr(voice, "file_id", None)
            if not voice_file_id:
                logger.error("Voice message missing file_id")
                return

            voice_path = None
            try:
                status_msg = await self._safe_reply_text(
                    message,
                    "🎧 _Mendengarkan rekaman suaramu sebentar..._",
                    parse_mode="Markdown",
                )
                voice_path = self.storage.get_voice_path(voice_file_id)
                if not tg_bot:
                    logger.error("No bot available to download voice note %s", voice_file_id)
                    return

                file = await tg_bot.get_file(voice_file_id)
                await file.download_to_drive(custom_path=voice_path)

                if self.storage.prune_if_empty(voice_path):
                    logger.warning("Rejected/pruned 0-byte voice note: %s", voice_path)
                    error_msg = "⚠️ File audio rekaman suara kosong (0-byte)."
                    if status_msg:
                        await self._safe_edit_text(status_msg, error_msg)
                    else:
                        await self._safe_reply_text(message, error_msg)
                    return

                transcriber = self.transcriber or stt.transcribe_audio
                res = transcriber(voice_path)
                if asyncio.iscoroutine(res) or hasattr(res, "__await__"):
                    transcribed_text = await res
                else:
                    transcribed_text = res
                transcribed_text = str(transcribed_text).strip()

                await self._safe_edit_text(status_msg, f'🗣️ "{transcribed_text}"')

                ingested = IngestedPrompt(
                    chat_id=chat_id,
                    thread_id=thread_id,
                    user_message_id=user_message_id,
                    prompt=transcribed_text,
                    files=(),
                )
                await self.on_ingested(ingested)
            except Exception as exc:
                logger.error("Failed to transcribe voice: %s", exc)
                error_msg = f"❌ Gagal mentranskripsikan audio: `{exc}`"
                if status_msg:
                    await self._safe_edit_text(status_msg, error_msg)
                else:
                    await self._safe_reply_text(message, error_msg)
            finally:
                if voice_path and voice_path.exists():
                    try:
                        voice_path.unlink()
                    except OSError:
                        pass
            return

        # 3. Single Document
        if getattr(message, "document", None):
            doc = message.document
            try:
                target_path = self.storage.resolve_safe_path(doc.file_name, doc.file_id)
            except PathTraversalError as exc:
                logger.warning("Path traversal attempt blocked: %s", exc)
                await self._safe_reply_text(message, "⚠️ Nama file tidak valid.")
                return

            await self._download_and_dispatch_single(
                file_id=doc.file_id,
                target_path=target_path,
                item_type="document",
                caption_raw=getattr(message, "caption", None),
                chat_id=chat_id,
                thread_id=thread_id,
                user_message_id=user_message_id,
                tg_bot=tg_bot,
            )
            return

        # 3. Single Photo
        if getattr(message, "photo", None):
            photos = message.photo
            if not photos:
                return
            photo = photos[-1]
            target_path = self.storage.get_photo_path(photo.file_id)

            await self._download_and_dispatch_single(
                file_id=photo.file_id,
                target_path=target_path,
                item_type="photo",
                caption_raw=getattr(message, "caption", None),
                chat_id=chat_id,
                thread_id=thread_id,
                user_message_id=user_message_id,
                tg_bot=tg_bot,
            )
            return

        # 4. Text Message
        if getattr(message, "text", None):
            prompt = normalize_command(message.text.strip())
            if not prompt:
                return

            ingested = IngestedPrompt(
                chat_id=chat_id,
                thread_id=thread_id,
                user_message_id=user_message_id,
                prompt=prompt,
                files=(),
            )
            await self.on_ingested(ingested)
            return
