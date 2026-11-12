"""Deep intake module consolidating file persistence, security boundaries, and prompt synthesis.

Anchors uploads under PROJECT_DIR/.gateway/uploads/ per ADR-0003, ADR-0004, and ADR-0006.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import functools
import html
import logging
import os
from pathlib import Path
import re
import threading
import time
from typing import (
    Any,
    Awaitable,
    Callable,
    Generic,
    Optional,
    ParamSpec,
    Protocol,
    Set,
    TypeVar,
)

from telegram import ForceReply

from . import config, db, stt, workspace
from .presentation import set_reaction, sync_topic_title, truncate_topic_title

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
    bot: Any = None


class PathTraversalError(ValueError):
    """Raised when an uploaded file path attempts to escape uploads_dir."""


_P = ParamSpec("_P")
_R = TypeVar("_R")


class _TrackerProtocol(Protocol):
    @classmethod
    def get_default(cls) -> object:
        ...


class _HybridTrackerMethod(Generic[_P, _R]):
    def __init__(self, fn: Callable[..., _R]) -> None:
        self.fn = fn

    def __get__(
        self,
        obj: Optional[object],
        cls: Optional[type[_TrackerProtocol]] = None,
    ) -> Callable[_P, _R]:
        if obj is None and cls is not None:
            @functools.wraps(self.fn)
            def class_wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
                default_inst = cls.get_default()
                return self.fn(default_inst, *args, **kwargs)

            return class_wrapper
        return self.fn.__get__(obj, cls)


_T = TypeVar("_T")


class _BaseEphemeralTracker(Generic[_T]):
    """Base generic in-memory ephemeral tracker bound to (chat_id, thread_id) with TTL."""

    _default: Any = None
    _default_lock: threading.Lock = threading.Lock()

    def __init_subclass__(cls, **kwargs: Any) -> None:
        super().__init_subclass__(**kwargs)
        cls._default = None
        cls._default_lock = threading.Lock()

    def __init__(
        self,
        ttl: float = 300.0,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl = ttl
        self.clock_fn = clock_fn
        self._entries: dict[tuple[int, int], tuple[_T, float]] = {}
        self._lock = threading.RLock()

    @classmethod
    def get_default(cls) -> Any:
        with cls._default_lock:
            if cls._default is None:
                cls._default = cls()
            return cls._default

    @classmethod
    def reset_default(cls) -> None:
        with cls._default_lock:
            cls._default = None

    @staticmethod
    def _normalize_key(chat_id: int | str, thread_id: Optional[int | str] = 0) -> tuple[int, int]:
        c_id: int = 0
        if isinstance(chat_id, int) and not isinstance(chat_id, bool):
            c_id = chat_id
        elif isinstance(chat_id, str):
            try:
                c_id = int(chat_id.strip())
            except ValueError:
                c_id = 0

        t_id: int = 0
        if isinstance(thread_id, int) and not isinstance(thread_id, bool):
            t_id = max(0, thread_id)
        elif isinstance(thread_id, str):
            try:
                t_id = max(0, int(thread_id.strip()))
            except ValueError:
                t_id = 0

        return (c_id, t_id)

    def _set_entry(
        self,
        chat_id: int | str,
        thread_id: Optional[int | str],
        value: _T,
    ) -> None:
        key = self._normalize_key(chat_id, thread_id)
        if key[0] == 0:
            return
        with self._lock:
            now = self.clock_fn()
            self._entries[key] = (value, now)

    @_HybridTrackerMethod
    def get_pending(self, chat_id: int | str, thread_id: Optional[int | str] = 0) -> Optional[_T]:
        key = self._normalize_key(chat_id, thread_id)
        if key[0] == 0:
            return None
        with self._lock:
            now = self.clock_fn()
            entry = self._entries.get(key)
            if not entry:
                return None
            val, timestamp = entry
            if (now - timestamp) > self.ttl:
                self._entries.pop(key, None)
                return None
            return val

    @_HybridTrackerMethod
    def consume_pending(self, chat_id: int | str, thread_id: Optional[int | str] = 0) -> Optional[_T]:
        key = self._normalize_key(chat_id, thread_id)
        if key[0] == 0:
            return None
        with self._lock:
            now = self.clock_fn()
            entry = self._entries.pop(key, None)
            if not entry:
                return None
            val, timestamp = entry
            if (now - timestamp) > self.ttl:
                return None
            return val

    @_HybridTrackerMethod
    def clear_pending(self, chat_id: int | str, thread_id: Optional[int | str] = 0) -> None:
        key = self._normalize_key(chat_id, thread_id)
        if key[0] == 0:
            return
        with self._lock:
            self._entries.pop(key, None)

    @_HybridTrackerMethod
    def prune_expired(self) -> int:
        with self._lock:
            now = self.clock_fn()
            expired_keys = [
                k for k, (_, timestamp) in list(self._entries.items())
                if (now - timestamp) > self.ttl
            ]
            pruned = 0
            for k in expired_keys:
                if self._entries.pop(k, None) is not None:
                    pruned += 1
            return pruned


class PendingDirectiveTracker(_BaseEphemeralTracker[str]):
    """In-memory ephemeral pending directive tracker bound to (chat_id, thread_id) with 5-minute TTL."""

    @_HybridTrackerMethod
    def set_pending(
        self,
        chat_id: int | str,
        thread_id: Optional[int | str],
        directive: str,
    ) -> None:
        if not directive or not isinstance(directive, str):
            return
        sanitized = directive.replace("\x00", "")
        sanitized = re.sub(r"[\r\n]+", " ", sanitized).strip()
        tokens = sanitized.split()
        if not tokens:
            return
        first_tok = re.sub(r"^/+", "/", tokens[0])
        command_name = first_tok.lstrip("/")
        command_name = re.sub(r"[\r\n\x00]", "", command_name)
        if not command_name:
            return
        clean_dir = normalize_command(f"/{command_name}")
        self._set_entry(chat_id, thread_id, clean_dir)


PENDING_TITLE_RENAME = "PENDING_TITLE_RENAME"


class PendingActionTracker(_BaseEphemeralTracker[str]):
    """In-memory ephemeral pending action tracker bound to (chat_id, thread_id) with 5-minute TTL."""

    PENDING_TITLE_RENAME: str = PENDING_TITLE_RENAME

    @_HybridTrackerMethod
    def set_pending(
        self,
        chat_id: int | str,
        thread_id: Optional[int | str] = 0,
        action: str = PENDING_TITLE_RENAME,
    ) -> None:
        if not action or not isinstance(action, str):
            return
        sanitized = action.strip()
        if not sanitized:
            return
        self._set_entry(chat_id, thread_id, sanitized)

    @_HybridTrackerMethod
    def has_pending(
        self,
        chat_id: int | str,
        thread_id: Optional[int | str] = 0,
        action: Optional[str] = None,
    ) -> bool:
        pending = self.get_pending(chat_id, thread_id)
        if pending is None:
            return False
        if action is not None:
            return pending == action
        return True

    set_action = set_pending

    @_HybridTrackerMethod
    def get_action(self, chat_id: int | str, thread_id: Optional[int | str] = 0) -> Optional[str]:
        return self.get_pending(chat_id, thread_id)

    @_HybridTrackerMethod
    def consume_action(self, chat_id: int | str, thread_id: Optional[int | str] = 0) -> Optional[str]:
        return self.consume_pending(chat_id, thread_id)

    @_HybridTrackerMethod
    def clear_action(self, chat_id: int | str, thread_id: Optional[int | str] = 0) -> None:
        self.clear_pending(chat_id, thread_id)

    has_action = has_pending


class UploadStorage:
    """Manages file persistence, collision deduplication, and traversal safety under uploads_dir."""

    def __init__(self, uploads_dir: Path) -> None:
        self._uploads_dir = Path(uploads_dir).resolve()
        self._ensure_storage_dir()

    @property
    def uploads_dir(self) -> Path:
        return self._uploads_dir

    @uploads_dir.setter
    def uploads_dir(self, value: Path) -> None:
        self._uploads_dir = Path(value).resolve()
        self._ensure_storage_dir()

    def _ensure_storage_dir(self) -> None:
        """Ensures uploads directory and automated .gitignore exist."""
        created = not self.uploads_dir.exists()
        self.uploads_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        if created:
            try:
                self.uploads_dir.chmod(0o700)
            except OSError:
                pass
        gitignore_path = self.uploads_dir / ".gitignore"
        if not gitignore_path.exists():
            try:
                gitignore_path.write_text("*\n!.gitignore\n", encoding="utf-8")
            except OSError:
                pass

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


_COMMAND_ALIASES: dict[str, str] = {
    "/grill_me": "/grill-me",
    "/teamwork": "/teamwork-preview",
}


def normalize_command(text: str) -> str:
    """Normalizes Telegram bot slash commands to Antigravity CLI format.

    - /grill_me -> /grill-me
    - /teamwork -> /teamwork-preview
    - Strips Telegram @bot mentions (e.g. /plan@my_bot -> /plan)
    - Strips null bytes and collapses multiple leading slashes safely
    """
    if not text:
        return ""
    if not isinstance(text, str):
        text = str(text)
    cleaned = text.replace("\x00", "")
    stripped = cleaned.strip()
    if not stripped.startswith("/"):
        return stripped

    stripped = re.sub(r"^/+", "/", stripped)

    parts = stripped.split(maxsplit=1)
    cmd_token = parts[0]
    rest = parts[1] if len(parts) > 1 else ""

    cmd_base = cmd_token.split("@")[0].lower()
    norm_cmd = _COMMAND_ALIASES.get(cmd_base, cmd_base)

    if rest:
        return f"{norm_cmd} {rest}"
    return norm_cmd


def _sanitize_envelope_attribute(value: object, max_length: int = 256) -> str:
    s = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(value))
    s = re.sub(r"[\r\n\t]+", " ", s)
    s = re.sub(r" +", " ", s).strip()
    if len(s) > max_length:
        s = s[:max_length]
    return html.escape(s, quote=True)


def resolve_sender(sender: Optional[object] = None, *, from_user: Optional[object] = None) -> str:
    user = from_user if from_user is not None else sender
    if user is None:
        return "unknown"
    if isinstance(user, str):
        cleaned = user.replace("\x00", "").strip()
        return cleaned if cleaned else "unknown"

    username = getattr(user, "username", None)
    first_name = getattr(user, "first_name", None)
    if isinstance(user, dict):
        username = username or user.get("username")
        first_name = first_name or user.get("first_name")

    if isinstance(username, str) and username.strip():
        u = username.strip().replace("\x00", "")
        if u:
            return f"@{u.lstrip('@')}"
    if isinstance(first_name, str) and first_name.strip():
        f = first_name.strip().replace("\x00", "")
        if f:
            return f
    return "unknown"


def format_context_envelope(
    source: str = "telegram",
    sender: Optional[object] = None,
    chat_type: str = "private",
    topic: Optional[str] = "General",
    message_id: int | str = 0,
    *,
    from_user: Optional[object] = None,
) -> str:
    """Formats an XML execution context envelope prepended to incoming prompts.

    Neutralizes attribute breakouts via XML entity escaping, strips binary null bytes,
    collapses internal whitespace so the resulting tag remains well-formed on a single line,
    falls back to 'unknown' for missing/empty senders, falls back to 'General' for
    blank/whitespace topics, and bounds attribute lengths to 256 characters.
    """
    resolved_sender = resolve_sender(sender=sender, from_user=from_user)
    if topic is None:
        resolved_topic = "General"
    else:
        cleaned_topic = str(topic).replace("\x00", "").strip()
        resolved_topic = cleaned_topic if cleaned_topic else "General"

    safe_source = _sanitize_envelope_attribute(source)
    safe_sender = _sanitize_envelope_attribute(resolved_sender)
    safe_chat_type = _sanitize_envelope_attribute(chat_type)
    safe_topic = _sanitize_envelope_attribute(resolved_topic)
    safe_message_id = _sanitize_envelope_attribute(message_id)

    return (
        f'<context source="{safe_source}" sender="{safe_sender}" '
        f'chat_type="{safe_chat_type}" topic="{safe_topic}" '
        f'message_id="{safe_message_id}" />'
    )


def format_reply_context(
    message_id: int | str | None,
    sender: Optional[object] = "unknown",
    text: Optional[str] = "",
) -> str:
    """Formats an XML reply context block prepended to incoming prompts.

    Attributes (id, sender) and inner text content are strictly sanitized using html.escape(..., quote=True)
    with non-XML control characters and binary null bytes stripped prior to escaping to neutralize attribute breakouts,
    tag injection, and XML malformedness exploits. Missing/empty senders fallback to 'unknown'.
    """
    safe_mid = 0 if message_id is None or (isinstance(message_id, str) and not message_id.strip()) else message_id
    safe_id = _sanitize_envelope_attribute(safe_mid)
    resolved_sender = resolve_sender(sender=sender)
    safe_sender = _sanitize_envelope_attribute(resolved_sender)
    raw_text = "" if text is None else str(text)
    clean_text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", raw_text)
    safe_text = html.escape(clean_text, quote=True)
    return f'<reply_context id="{safe_id}" sender="{safe_sender}">{safe_text}</reply_context>'


TELEGRAM_SERVICE_MESSAGE_ATTRS: frozenset[str] = frozenset({
    "forum_topic_created",
    "forum_topic_edited",
    "forum_topic_closed",
    "forum_topic_reopened",
    "general_forum_topic_hidden",
    "general_forum_topic_unhidden",
    "pinned_message",
    "new_chat_members",
    "left_chat_member",
    "new_chat_title",
    "new_chat_photo",
    "delete_chat_photo",
    "group_chat_created",
    "supergroup_chat_created",
    "channel_chat_created",
    "message_auto_delete_timer_changed",
    "migrate_to_chat_id",
    "migrate_from_chat_id",
    "video_chat_scheduled",
    "video_chat_started",
    "video_chat_ended",
    "video_chat_participants_invited",
    "chat_shared",
    "users_shared",
    "user_shared",
    "write_access_allowed",
    "proximity_alert_triggered",
    "boost_added",
    "chat_background_set",
    "giveaway_created",
    "giveaway",
    "giveaway_winners",
    "giveaway_completed",
    "successful_payment",
    "refunded_payment",
    "chat_owner_left",
    "chat_owner_changed",
    "managed_bot_created",
    "poll_option_added",
    "poll_option_deleted",
    "connected_website",
})


def _get_message_attr(msg: object, attr: str) -> Optional[object]:
    """Safely extracts an attribute or dict key from a message, avoiding MagicMock auto-generation."""
    if msg is None:
        return None
    if isinstance(msg, dict):
        return msg.get(attr)
    if hasattr(msg, "_mock_children"):
        mock_dict = getattr(msg, "__dict__", {})
        if attr in mock_dict:
            return mock_dict[attr]
        mock_children = getattr(msg, "_mock_children", {})
        if attr in mock_children:
            return mock_children[attr]
        return None
    return getattr(msg, attr, None)


def _is_service_message(msg: object) -> bool:
    """Detects whether a message is a Telegram service notification."""
    if msg is None:
        return False
    if _get_message_attr(msg, "is_service") is True:
        return True
    if _get_message_attr(msg, "service") is True:
        return True
    if _get_message_attr(msg, "service_notification") is True:
        return True
    for attr in TELEGRAM_SERVICE_MESSAGE_ATTRS:
        val = _get_message_attr(msg, attr)
        if val is not None and bool(val):
            return True
    return False


def resolve_reply_context(
    message: Any,
    bot_id: Optional[int | str] = None,
) -> Optional[str]:
    """Extracts and formats replied or quoted message context with bot disambiguation and length truncation."""
    try:
        if message is None:
            return None

        reply_msg = getattr(message, "reply_to_message", None)
        quote_obj = getattr(message, "quote", None)
        if reply_msg is None and isinstance(message, dict):
            reply_msg = message.get("reply_to_message")
            if quote_obj is None:
                quote_obj = message.get("quote")

        if reply_msg is None:
            return None

        if _is_service_message(reply_msg):
            return None

        mid = getattr(reply_msg, "message_id", None)
        if mid is None and isinstance(reply_msg, dict):
            mid = reply_msg.get("message_id")
        if mid is None or not isinstance(mid, (int, str)):
            logger.debug(
                "Malformed or partial reply_to_message: message_id is missing or invalid (%r)",
                mid,
            )
            return None
        if isinstance(mid, str) and not mid.strip():
            logger.debug("Malformed or partial reply_to_message: message_id is empty string")
            return None

        active_bot_id = bot_id
        if active_bot_id is None:
            bot_obj = getattr(message, "bot", None) or getattr(message, "_bot", None)
            if bot_obj is None and hasattr(message, "get_bot"):
                try:
                    bot_obj = message.get_bot()
                except Exception:
                    pass
            if bot_obj is not None:
                active_bot_id = getattr(bot_obj, "id", None)
        if active_bot_id is None:
            token = getattr(config, "TELEGRAM_BOT_TOKEN", "")
            if token and ":" in token:
                try:
                    active_bot_id = token.split(":", 1)[0]
                except Exception:
                    pass

        from_user = getattr(reply_msg, "from_user", None)
        if from_user is None and isinstance(reply_msg, dict):
            from_user = reply_msg.get("from_user") or reply_msg.get("from")

        is_bot = False
        sender_id = None
        if from_user is not None:
            raw_is_bot = (
                getattr(from_user, "is_bot", False)
                if not isinstance(from_user, dict)
                else from_user.get("is_bot", False)
            )
            is_bot = (
                raw_is_bot is True
                or raw_is_bot == 1
                or (isinstance(raw_is_bot, str) and raw_is_bot.lower() in ("true", "1"))
            )
            raw_sender_id = (
                getattr(from_user, "id", None)
                if not isinstance(from_user, dict)
                else from_user.get("id")
            )
            sender_id = raw_sender_id if isinstance(raw_sender_id, (int, str)) else None

        if is_bot or (
            active_bot_id is not None
            and sender_id is not None
            and str(sender_id) == str(active_bot_id)
        ):
            sender: str = "assistant"
        else:
            sender = resolve_sender(from_user=from_user)
            if sender == "unknown":
                raw_sender = getattr(reply_msg, "sender", None)
                if raw_sender is None and isinstance(reply_msg, dict):
                    raw_sender = reply_msg.get("sender")
                if raw_sender is not None:
                    sender = resolve_sender(sender=raw_sender)

            if sender == "unknown":
                sender_chat = getattr(reply_msg, "sender_chat", None)
                if sender_chat is None and isinstance(reply_msg, dict):
                    sender_chat = reply_msg.get("sender_chat")
                if sender_chat is not None:
                    chat_username = (
                        getattr(sender_chat, "username", None)
                        if not isinstance(sender_chat, dict)
                        else sender_chat.get("username")
                    )
                    chat_title = (
                        getattr(sender_chat, "title", None)
                        if not isinstance(sender_chat, dict)
                        else sender_chat.get("title")
                    )
                    if isinstance(chat_username, str) and chat_username.strip():
                        sender = f"@{chat_username.strip().lstrip('@')}"
                    elif isinstance(chat_title, str) and chat_title.strip():
                        sender = chat_title.strip()

        raw_text: Optional[str] = None
        if quote_obj is not None:
            q_text = (
                quote_obj
                if isinstance(quote_obj, str)
                else (
                    quote_obj.get("text")
                    if isinstance(quote_obj, dict)
                    else getattr(quote_obj, "text", None)
                )
            )
            if not isinstance(q_text, str) or not q_text.strip():
                return None
            raw_text = q_text

        if raw_text is None:
            t = _get_message_attr(reply_msg, "text")
            if isinstance(t, str) and t.strip():
                raw_text = t
            else:
                c = _get_message_attr(reply_msg, "caption")
                if isinstance(c, str) and c.strip():
                    raw_text = c

        if raw_text is None:
            photo = _get_message_attr(reply_msg, "photo")
            if photo:
                raw_text = "[Photo]"
            else:
                doc = _get_message_attr(reply_msg, "document")
                if doc:
                    doc_name: Optional[str] = None
                    if isinstance(doc, str) and doc.strip():
                        doc_name = doc.strip()
                    elif isinstance(doc, dict):
                        raw_fn = doc.get("file_name") or doc.get("filename")
                        if isinstance(raw_fn, str) and raw_fn.strip():
                            doc_name = raw_fn.strip()
                    else:
                        raw_fn = _get_message_attr(doc, "file_name") or _get_message_attr(doc, "filename")
                        if isinstance(raw_fn, str) and raw_fn.strip():
                            doc_name = raw_fn.strip()

                    if doc_name:
                        raw_text = f"[Document: {doc_name}]"
                    else:
                        raw_text = "[Document]"
                else:
                    voice = _get_message_attr(reply_msg, "voice") or _get_message_attr(reply_msg, "voice_note")
                    if voice:
                        raw_text = "[Voice Note]"

        if raw_text is None or not str(raw_text).strip():
            return None

        clean_text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", raw_text)
        max_reply_length = 1000
        truncation_suffix = "\n... [teks terpotong]"
        if len(clean_text) > max_reply_length:
            body_text = clean_text[:max_reply_length] + truncation_suffix
        else:
            body_text = clean_text

        return format_reply_context(message_id=mid, sender=sender, text=body_text)
    except AttributeError as exc:
        logger.debug("AttributeError while extracting reply context: %s", exc, exc_info=True)
        return None
    except Exception:
        logger.debug("Failed to extract reply context from message", exc_info=True)
        return None


def _extract_reply_context_safe(message: Any, tg_bot: Any = None) -> Optional[str]:
    """Extracts and formats reply context while catching attribute/runtime errors safely."""
    raw_bot_id = getattr(tg_bot, "id", None)
    bot_id = raw_bot_id if isinstance(raw_bot_id, (int, str)) else None
    try:
        return resolve_reply_context(message, bot_id=bot_id)
    except AttributeError as exc:
        logger.debug("AttributeError extracting reply context: %s", exc, exc_info=True)
        return None
    except Exception as exc:
        logger.debug("Failed extracting reply context: %s", exc, exc_info=True)
        return None


def _assemble_prompt(
    body: str,
    envelope: Optional[str] = None,
    reply_ctx: Optional[str] = None,
    directive: Optional[str] = None,
) -> str:
    """Assembles prompt with envelope header, optional reply context, and body instruction."""
    norm_directive: Optional[str] = None
    if directive and isinstance(directive, str):
        sanitized = directive.replace("\x00", "")
        sanitized = re.sub(r"[\r\n]+", " ", sanitized).strip()
        tokens = sanitized.split()
        if tokens:
            first_tok = re.sub(r"^/+", "/", tokens[0])
            command_name = first_tok.lstrip("/")
            command_name = re.sub(r"[\r\n\x00]", "", command_name)
            if command_name:
                norm_directive = normalize_command(f"/{command_name}")

    clean_env = (
        envelope.replace("\x00", "").strip()
        if envelope and isinstance(envelope, str) and envelope.replace("\x00", "").strip()
        else None
    )
    clean_reply = (
        reply_ctx.replace("\x00", "").strip()
        if reply_ctx and isinstance(reply_ctx, str) and reply_ctx.replace("\x00", "").strip()
        else None
    )
    clean_body = (
        body.replace("\x00", "").strip()
        if body and isinstance(body, str)
        else ""
    )

    if norm_directive:
        first_line = f"{norm_directive} {clean_env}" if clean_env else norm_directive
        if clean_body and not clean_env and not clean_reply:
            return f"{norm_directive} {clean_body}"
        components = [first_line]
        if clean_reply:
            components.append(clean_reply)
        if clean_body:
            components.append(clean_body)
        return "\n".join(components)

    components: list[str] = []
    if clean_env:
        components.append(clean_env)
    if clean_reply:
        components.append(clean_reply)
    if clean_body:
        components.append(clean_body)
    return "\n".join(components)


async def resolve_context_envelope(
    message: Any,
    chat_id: int,
    thread_id: int,
    user_message_id: Optional[int],
) -> Optional[str]:
    if not getattr(config, "INJECT_ORIGIN_METADATA", True):
        return None

    chat_type = "private"
    if hasattr(message, "chat") and message.chat:
        ct = getattr(message.chat, "type", None)
        if isinstance(ct, str) and ct.strip():
            chat_type = ct.strip()
    elif hasattr(message, "chat_type") and isinstance(message.chat_type, str):
        chat_type = message.chat_type.strip()

    topic_val: Optional[str] = None
    for attr in ("topic", "topic_name", "forum_topic_name"):
        raw = getattr(message, attr, None)
        if isinstance(raw, str) and raw.strip():
            topic_val = raw.strip()
            break

    if not topic_val:
        reply_to = getattr(message, "reply_to_message", None)
        if reply_to:
            ftc = _get_message_attr(reply_to, "forum_topic_created")
            if ftc and isinstance(getattr(ftc, "name", None), str):
                name_str = ftc.name.strip()
                if name_str:
                    topic_val = name_str

    if not topic_val:
        ftc = _get_message_attr(message, "forum_topic_created")
        if ftc and isinstance(getattr(ftc, "name", None), str):
            name_str = ftc.name.strip()
            if name_str:
                topic_val = name_str

    if not topic_val and chat_id and thread_id:
        try:
            topic_record = await db.get_topic(chat_id, thread_id)
            if topic_record and isinstance(topic_record.get("topic_name"), str):
                rec_name = topic_record["topic_name"].strip()
                if rec_name:
                    topic_val = rec_name
        except Exception:
            logger.debug(
                "Failed to resolve topic name from database for chat %s thread %s",
                chat_id,
                thread_id,
                exc_info=True,
            )

    sender_val = getattr(message, "from_user", None) or getattr(message, "sender", None)
    return format_context_envelope(
        source="telegram",
        chat_type=chat_type,
        topic=topic_val if isinstance(topic_val, str) else None,
        message_id=user_message_id if user_message_id is not None else 0,
        from_user=sender_val,
    )


@dataclass
class _MediaGroupBuffer:
    """Buffer state for a Telegram media group (album)."""

    chat_id: int
    thread_id: int
    user_message_id: Optional[int]
    bot: Any
    files: list[Path] = field(default_factory=list)
    captions: list[str] = field(default_factory=list)
    download_tasks: list[asyncio.Task] = field(default_factory=list)
    timer_task: Optional[asyncio.Task] = None
    created_at: float = field(default_factory=time.monotonic)
    item_count: int = 0
    failed_count: int = 0
    target_paths: set[Path] = field(default_factory=set)
    ordered_target_paths: list[Path] = field(default_factory=list)
    successful_paths: set[Path] = field(default_factory=set)
    cancelled: bool = False
    leading_message: Any = None
    storage: Optional[UploadStorage] = None
    storage_task: Optional[asyncio.Task[UploadStorage]] = None


class AlbumDebouncer:
    """Manages Telegram media group (album) aggregation, trailing-edge debounce, and download synchronization."""

    def __init__(
        self,
        storage: UploadStorage,
        on_ingested: Callable[[IngestedPrompt], Awaitable[None]],
        debounce_window: float = 0.6,
        download_timeout: float = 30.0,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock_fn: Callable[[], float] = time.monotonic,
        directive_tracker: Optional[PendingDirectiveTracker] = None,
        storage_resolver: Optional[Callable[[int, int], Awaitable[UploadStorage]]] = None,
    ) -> None:
        self.storage = storage
        self.on_ingested = on_ingested
        self.debounce_window = debounce_window
        self.download_timeout = download_timeout
        self.sleep_fn = sleep_fn
        self.clock_fn = clock_fn
        self._directive_tracker = directive_tracker
        self.storage_resolver = storage_resolver
        self._buffers: dict[str, _MediaGroupBuffer] = {}

    @property
    def directive_tracker(self) -> PendingDirectiveTracker:
        if self._directive_tracker is not None:
            return self._directive_tracker
        return PendingDirectiveTracker.get_default()

    @directive_tracker.setter
    def directive_tracker(self, value: Optional[PendingDirectiveTracker]) -> None:
        self._directive_tracker = value

    @property
    def buffers(self) -> dict[str, _MediaGroupBuffer]:
        return self._buffers

    async def _safe_reply_text(self, message: Any, text: str) -> None:
        fn = getattr(message, "reply_text", None)
        if callable(fn):
            try:
                res = fn(text)
                if asyncio.iscoroutine(res) or hasattr(res, "__await__"):
                    await res
            except Exception:
                pass

    async def _download_item(
        self,
        buf: _MediaGroupBuffer,
        file_id: Optional[str],
        target_path: Path,
        item_type: str,
        bot: Any,
    ) -> None:
        if not file_id or not bot:
            logger.error("Missing file_id or bot for %s download in album", item_type)
            buf.failed_count += 1
            return

        try:
            async def _do_download() -> None:
                file = await bot.get_file(file_id)
                await file.download_to_drive(custom_path=target_path)

            await asyncio.wait_for(_do_download(), timeout=self.download_timeout)

            active_storage = buf.storage or self.storage
            if target_path.exists() and active_storage.prune_if_empty(target_path):
                logger.warning("Rejected/pruned 0-byte %s: %s", item_type, target_path)
                buf.failed_count += 1
                return

            buf.successful_paths.add(target_path)
            buf.files.append(target_path)
        except asyncio.CancelledError:
            if target_path.exists():
                try:
                    target_path.unlink()
                except OSError:
                    pass
            raise
        except Exception as exc:
            logger.warning("Failed to download %s %s in album: %s", item_type, file_id, exc)
            buf.failed_count += 1
            if target_path.exists():
                try:
                    target_path.unlink()
                except OSError:
                    pass

    async def _debounce_and_flush(self, key: str) -> None:
        try:
            await self.sleep_fn(self.debounce_window)
            await self._flush_buffer(key)
        except asyncio.CancelledError:
            return

    async def _flush_buffer(self, key: str) -> None:
        buf = self._buffers.get(key)
        if not buf or buf.cancelled:
            return

        if (
            buf.timer_task
            and not buf.timer_task.done()
            and asyncio.current_task() is not buf.timer_task
        ):
            buf.timer_task.cancel()

        # Await all registered download tasks
        if buf.download_tasks:
            await asyncio.gather(*buf.download_tasks, return_exceptions=True)

        if buf.cancelled:
            return

        # Ensure buffer is still current in _buffers
        if self._buffers.get(key) is not buf:
            return
        self._buffers.pop(key, None)

        unique_captions = list(
            dict.fromkeys(
                normalize_command(c.strip())
                for c in buf.captions
                if c and c.strip()
            )
        )
        combined_caption = " ".join(unique_captions).strip()

        successful_files = list(
            dict.fromkeys(
                p for p in buf.ordered_target_paths
                if p in buf.successful_paths
            )
        )

        if not successful_files and not combined_caption:
            return

        if successful_files:
            file_list_str = "\n".join(f"- `{p.name}`" for p in successful_files)
            prompt = f"Pengguna mengunggah {len(successful_files)} file ke workspace:\n{file_list_str}"
            if combined_caption:
                prompt += f"\n\nPesan/Instruksi Pengguna: {combined_caption}"
        else:
            prompt = combined_caption

        if buf.failed_count > 0:
            note = f"[Catatan: Gagal mengunduh {buf.failed_count} lampiran]"
            if prompt:
                prompt += f"\n\n{note}"
            else:
                prompt = note

        envelope = await resolve_context_envelope(
            message=buf.leading_message,
            chat_id=buf.chat_id,
            thread_id=buf.thread_id,
            user_message_id=buf.user_message_id,
        )
        reply_ctx: Optional[str] = None
        if envelope and getattr(config, "INJECT_REPLY_CONTEXT", True):
            reply_ctx = _extract_reply_context_safe(buf.leading_message, buf.bot)

        directive = self.directive_tracker.consume_pending(buf.chat_id, buf.thread_id)
        prompt = _assemble_prompt(prompt, envelope=envelope, reply_ctx=reply_ctx, directive=directive)

        ingested = IngestedPrompt(
            chat_id=buf.chat_id,
            thread_id=buf.thread_id,
            user_message_id=buf.user_message_id,
            prompt=prompt,
            files=tuple(successful_files),
            bot=buf.bot,
        )
        await self.on_ingested(ingested)

    async def add_message(
        self,
        message: Any,
        bot: Any,
        storage: Optional[UploadStorage] = None,
    ) -> None:
        """Synchronously registers buffer on arrival and coordinates trailing-edge download synchronization."""
        media_group_id = getattr(message, "media_group_id", None)
        if media_group_id is None:
            return

        chat_id = getattr(message, "chat_id", None)
        if not isinstance(chat_id, int):
            chat = getattr(message, "chat", None)
            cid = getattr(chat, "id", None) if chat else None
            chat_id = cid if isinstance(cid, int) else 0

        raw_thread = getattr(message, "message_thread_id", None)
        thread_id = raw_thread if isinstance(raw_thread, int) else 0
        raw_msg_id = getattr(message, "message_id", None)
        user_message_id = raw_msg_id if isinstance(raw_msg_id, int) else None
        tg_bot = bot or getattr(message, "get_bot", lambda: None)() or getattr(message, "bot", None)

        key = f"{chat_id}:{media_group_id}"

        # 1. Synchronous Buffer Registration (strictly before any await)
        if key not in self._buffers:
            self._buffers[key] = _MediaGroupBuffer(
                chat_id=chat_id,
                thread_id=thread_id,
                user_message_id=user_message_id,
                bot=tg_bot,
                created_at=self.clock_fn(),
                leading_message=message,
                storage=storage,
            )
        buf = self._buffers[key]
        if buf.storage is None and storage is not None:
            buf.storage = storage
        if buf.leading_message is None and message is not None:
            buf.leading_message = message

        if buf.storage is None:
            if self.storage_resolver is not None:
                try:
                    if buf.storage_task is None:
                        buf.storage_task = asyncio.create_task(
                            self.storage_resolver(chat_id, thread_id)
                        )
                    buf.storage = await buf.storage_task
                except Exception as exc:
                    logger.error("Failed to resolve storage in album debouncer: %s", exc)
                    await self._safe_reply_text(
                        message,
                        "⚠️ Target project workspace is inaccessible or invalid.",
                    )
                    buf.failed_count += 1
                    active_bot = tg_bot or buf.bot
                    await set_reaction(active_bot, chat_id, user_message_id, None)
                    return
            else:
                buf.storage = self.storage

        # 2. Maximum 10-item cap boundary
        if buf.item_count >= 10:
            logger.warning("Media group %s exceeded 10-item cap; ignoring item", key)
            return
        buf.item_count += 1

        if buf.user_message_id is None:
            buf.user_message_id = user_message_id
        if buf.bot is None and tg_bot:
            buf.bot = tg_bot

        caption = getattr(message, "caption", None)
        if caption and caption.strip():
            buf.captions.append(caption.strip())

        doc = getattr(message, "document", None)
        photo = getattr(message, "photo", None)

        if not doc and not photo:
            return

        active_storage = buf.storage or self.storage
        if doc:
            item_type = "document"
            try:
                target_path = active_storage.resolve_safe_path(
                    raw_filename=getattr(doc, "file_name", None),
                    file_id=getattr(doc, "file_id", "doc"),
                    existing_in_batch=buf.target_paths,
                )
                buf.target_paths.add(target_path)
                buf.ordered_target_paths.append(target_path)
            except PathTraversalError as exc:
                logger.warning("Path traversal attempt in media group %s blocked: %s", key, exc)
                buf.failed_count += 1
                await self._safe_reply_text(message, "⚠️ Nama file tidak valid.")
                if not buf.target_paths and not buf.captions and not buf.download_tasks:
                    self._buffers.pop(key, None)
                return
            file_id = getattr(doc, "file_id", None)
        else:
            item_type = "photo"
            if isinstance(photo, list) and photo:
                best_photo = photo[-1]
            else:
                best_photo = photo
            raw_fid = getattr(best_photo, "file_id", "photo")
            file_id = str(raw_fid) if raw_fid else "photo"
            target_path = active_storage.get_photo_path(file_id)
            buf.target_paths.add(target_path)
            buf.ordered_target_paths.append(target_path)

        # 3. Trailing-edge debounce timer reset
        if buf.timer_task and not buf.timer_task.done():
            buf.timer_task.cancel()
        buf.timer_task = asyncio.create_task(self._debounce_and_flush(key))

        # 4. Kick off concurrent download task
        active_bot = tg_bot or buf.bot
        download_task = asyncio.create_task(
            self._download_item(
                buf=buf,
                file_id=file_id,
                target_path=target_path,
                item_type=item_type,
                bot=active_bot,
            )
        )
        buf.download_tasks.append(download_task)

    async def shutdown(self, timeout: float = 2.0) -> None:
        """Gracefully flushes in-flight album debouncing and awaits downloads within timeout.

        Cancels straggling tasks and unlinks partial files if timeout expires.
        """
        if not self._buffers:
            return

        tasks_to_wait: list[asyncio.Task] = []
        for key, buf in list(self._buffers.items()):
            if buf.timer_task and not buf.timer_task.done():
                tasks_to_wait.append(buf.timer_task)
            else:
                tasks_to_wait.append(asyncio.create_task(self._flush_buffer(key)))

        try:
            await asyncio.wait_for(
                asyncio.gather(*tasks_to_wait),
                timeout=timeout,
            )
        except (asyncio.TimeoutError, TimeoutError):
            logger.warning(
                "Album debouncer shutdown timed out after %ss; cancelling active tasks",
                timeout,
            )
            for buf in self._buffers.values():
                buf.cancelled = True

            tasks_to_cancel: list[asyncio.Task] = []
            for buf in self._buffers.values():
                if buf.timer_task and not buf.timer_task.done():
                    buf.timer_task.cancel()
                    tasks_to_cancel.append(buf.timer_task)
                if buf.storage_task and not buf.storage_task.done():
                    buf.storage_task.cancel()
                    tasks_to_cancel.append(buf.storage_task)
                for dt in buf.download_tasks:
                    if not dt.done():
                        dt.cancel()
                        tasks_to_cancel.append(dt)
            for t in tasks_to_wait:
                if not t.done():
                    t.cancel()
                    tasks_to_cancel.append(t)

            if tasks_to_cancel:
                await asyncio.gather(*tasks_to_cancel, return_exceptions=True)

            for buf in list(self._buffers.values()):
                all_paths = set(buf.target_paths) | set(buf.files) | set(buf.successful_paths)
                for path in all_paths:
                    if path.exists():
                        try:
                            path.unlink()
                        except OSError:
                            pass
                buf.download_tasks.clear()
                buf.target_paths.clear()
                buf.ordered_target_paths.clear()
                buf.successful_paths.clear()
                buf.files.clear()
            self._buffers.clear()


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
        download_timeout: float = 30.0,
        directive_tracker: Optional[PendingDirectiveTracker] = None,
        action_tracker: Optional[PendingActionTracker] = None,
        db_path: Optional[Path] = None,
    ) -> None:
        self._uploads_dir = Path(uploads_dir).resolve()
        self.storage = UploadStorage(self._uploads_dir)
        self.db_path = db_path
        self._topic_storages: dict[Path, UploadStorage] = {self._uploads_dir: self.storage}
        self.on_ingested = on_ingested
        self.transcriber = transcriber
        self.debounce_window = debounce_window
        self.sleep_fn = sleep_fn
        self.clock_fn = clock_fn
        self.enable_voice = enable_voice
        self.download_timeout = download_timeout
        self._directive_tracker = directive_tracker
        self._action_tracker = action_tracker
        self.album_debouncer = AlbumDebouncer(
            storage=self.storage,
            on_ingested=self.on_ingested,
            debounce_window=self.debounce_window,
            download_timeout=self.download_timeout,
            sleep_fn=self.sleep_fn,
            clock_fn=self.clock_fn,
            directive_tracker=self._directive_tracker,
            storage_resolver=self.resolve_topic_storage,
        )

    @property
    def directive_tracker(self) -> PendingDirectiveTracker:
        if self._directive_tracker is not None:
            return self._directive_tracker
        return PendingDirectiveTracker.get_default()

    @directive_tracker.setter
    def directive_tracker(self, value: Optional[PendingDirectiveTracker]) -> None:
        self._directive_tracker = value
        if hasattr(self, "album_debouncer") and self.album_debouncer is not None:
            self.album_debouncer.directive_tracker = value

    @property
    def action_tracker(self) -> PendingActionTracker:
        if self._action_tracker is not None:
            return self._action_tracker
        return PendingActionTracker.get_default()

    @action_tracker.setter
    def action_tracker(self, value: Optional[PendingActionTracker]) -> None:
        self._action_tracker = value

    @property
    def uploads_dir(self) -> Path:
        return self._uploads_dir

    @uploads_dir.setter
    def uploads_dir(self, value: Path) -> None:
        self._uploads_dir = Path(value).resolve()
        self.storage.uploads_dir = self._uploads_dir
        self._topic_storages[self._uploads_dir] = self.storage

    async def resolve_topic_storage(self, chat_id: int, thread_id: int) -> UploadStorage:
        """Resolve topic-scoped UploadStorage instance.

        When LOCK_SINGLE_PROJECT is True or topic is not bound to a workspace outside
        PROJECT_DIR, returns self.storage (global uploads_dir).
        When bound outside PROJECT_DIR, verifies containment and target existence (failing closed
        if absent or invalid), ensures target_project/.gateway/uploads exists with mode 0700 and
        target_project/.gitignore includes .gateway/, then returns topic-scoped UploadStorage.
        """
        if getattr(config, "LOCK_SINGLE_PROJECT", False):
            return self.storage

        try:
            topic = await db.get_topic(chat_id, thread_id, db_path=self.db_path)
        except Exception as exc:
            logger.warning(
                "Error retrieving topic (%s, %s) for storage resolution: %s",
                chat_id,
                thread_id,
                exc,
            )
            return self.storage

        if not topic:
            return self.storage

        ws_str = topic.get("workspace_path")
        if not ws_str:
            return self.storage

        resolved = workspace.resolve_workspace_target(ws_str)

        if resolved.is_home_anchor:
            return self.storage

        target_project = resolved.path
        if not target_project.is_dir():
            logger.error(
                "Bound target project directory does not exist for topic (%s, %s): %s",
                chat_id,
                thread_id,
                target_project,
            )
            raise FileNotFoundError(
                f"Bound target project directory does not exist: {target_project}"
            )

        gateway_dir = target_project / ".gateway"
        created_gw = not gateway_dir.exists()
        gateway_dir.mkdir(mode=0o700, exist_ok=True)
        if created_gw:
            try:
                gateway_dir.chmod(0o700)
            except OSError:
                pass

        uploads_dir = gateway_dir / "uploads"
        created_up = not uploads_dir.exists()
        uploads_dir.mkdir(mode=0o700, exist_ok=True)
        if created_up:
            try:
                uploads_dir.chmod(0o700)
            except OSError:
                pass

        if uploads_dir.exists() and not os.access(uploads_dir, os.W_OK):
            raise PermissionError(f"Uploads directory is not writable: {uploads_dir}")

        workspace.ensure_project_gateway_gitignore(target_project)

        resolved_uploads = uploads_dir.resolve()
        if resolved_uploads in self._topic_storages:
            return self._topic_storages[resolved_uploads]

        storage = UploadStorage(resolved_uploads)
        self._topic_storages[resolved_uploads] = storage
        return storage

    async def shutdown(self, timeout: float = 2.0) -> None:
        """Gracefully flushes in-flight album debouncing and awaits downloads within timeout.

        Cancels straggling tasks and unlinks partial files if timeout expires.
        """
        await self.album_debouncer.shutdown(timeout=timeout)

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

    async def _resolve_context_envelope(
        self,
        message: Any,
        chat_id: int,
        thread_id: int,
        user_message_id: Optional[int],
    ) -> Optional[str]:
        return await resolve_context_envelope(
            message=message,
            chat_id=chat_id,
            thread_id=thread_id,
            user_message_id=user_message_id,
        )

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
        message: Optional[Any] = None,
        envelope: Optional[str] = None,
        storage: Optional[UploadStorage] = None,
    ) -> None:
        if not tg_bot:
            logger.error("No bot available to download %s %s", item_type, file_id)
            if target_path and target_path.exists():
                try:
                    target_path.unlink()
                except OSError:
                    pass
            return

        try:
            file = await asyncio.wait_for(
                tg_bot.get_file(file_id),
                timeout=self.download_timeout,
            )
            await asyncio.wait_for(
                file.download_to_drive(custom_path=target_path),
                timeout=self.download_timeout,
            )
        except (asyncio.TimeoutError, TimeoutError) as exc:
            logger.warning(
                "Timeout downloading %s %s: %s", item_type, file_id, exc
            )
            if target_path and target_path.exists():
                try:
                    target_path.unlink()
                except OSError:
                    pass
            return
        except Exception as exc:
            logger.error(
                "Failed to download %s %s: %s", item_type, file_id, exc
            )
            if target_path and target_path.exists():
                try:
                    target_path.unlink()
                except OSError:
                    pass
            return

        active_storage = storage or self.storage
        if active_storage.prune_if_empty(target_path):
            logger.warning("Rejected/pruned 0-byte %s: %s", item_type, target_path)
            return

        caption = normalize_command((caption_raw or "").strip())
        prompt = f"User uploaded {item_type} to '{target_path}'. Caption: {caption}".strip()

        if envelope is None and message is not None:
            envelope = await self._resolve_context_envelope(
                message=message,
                chat_id=chat_id,
                thread_id=thread_id,
                user_message_id=user_message_id,
            )

        reply_ctx: Optional[str] = None
        if envelope and getattr(config, "INJECT_REPLY_CONTEXT", True) and message is not None:
            reply_ctx = _extract_reply_context_safe(message, tg_bot)

        directive = self.directive_tracker.consume_pending(chat_id, thread_id)
        prompt = _assemble_prompt(prompt, envelope=envelope, reply_ctx=reply_ctx, directive=directive)

        ingested = IngestedPrompt(
            chat_id=chat_id,
            thread_id=thread_id,
            user_message_id=user_message_id,
            prompt=prompt,
            files=(target_path,),
            bot=tg_bot,
        )
        await self.on_ingested(ingested)

    async def handle_message(self, message: Any, bot: Any) -> None:
        """Main entry point for incoming Telegram messages.

        Processes text, single documents/photos, voice notes, and media groups.
        Dispatches completed IngestedPrompt to on_ingested.
        """
        if not message:
            return

        self.directive_tracker.prune_expired()
        self.action_tracker.prune_expired()

        raw_chat = getattr(message, "chat_id", None)
        if not isinstance(raw_chat, int) and hasattr(message, "chat") and message.chat:
            raw_chat = getattr(message.chat, "id", None)
        chat_id = raw_chat if isinstance(raw_chat, int) else 0

        raw_thread = getattr(message, "message_thread_id", None)
        thread_id = raw_thread if isinstance(raw_thread, int) else 0

        raw_mid = getattr(message, "message_id", None)
        user_message_id = raw_mid if isinstance(raw_mid, int) else None
        tg_bot = bot or getattr(message, "get_bot", lambda: None)() or getattr(message, "bot", None)

        if self.action_tracker.get_pending(chat_id, thread_id) == PENDING_TITLE_RENAME:
            raw_text = getattr(message, "text", None)
            if raw_text is None:
                raw_text = getattr(message, "caption", None)

            clean_title = ""
            if raw_text is not None:
                sanitized_raw = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", str(raw_text))
                clean_title = " ".join(sanitized_raw.split()).strip()
            sanitized_title = truncate_topic_title(clean_title).strip()

            if not sanitized_title:
                await self._safe_reply_text(
                    message,
                    "Please provide a valid non-empty title for this topic:",
                    reply_markup=ForceReply(selective=True),
                )
                return

            if self.action_tracker.consume_pending(chat_id, thread_id) == PENDING_TITLE_RENAME:
                result = await sync_topic_title(chat_id, thread_id, sanitized_title, tg_bot)
                await self._safe_reply_text(message, result.message)
                return

        # 1. Media groups (albums)
        raw_mg_id = getattr(message, "media_group_id", None)
        if isinstance(raw_mg_id, (str, int)) and str(raw_mg_id).strip():
            await self.album_debouncer.add_message(message, tg_bot)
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
                    "🎧 _Listening to voice note..._",
                    parse_mode="Markdown",
                )
                try:
                    storage = await self.resolve_topic_storage(chat_id, thread_id)
                except Exception as exc:
                    logger.error("Failed to resolve storage for voice note: %s", exc)
                    error_msg = "⚠️ Target project workspace is inaccessible or invalid."
                    if status_msg:
                        await self._safe_edit_text(status_msg, error_msg)
                    else:
                        await self._safe_reply_text(message, error_msg)
                    await set_reaction(tg_bot, chat_id, user_message_id, None)
                    return

                voice_path = storage.get_voice_path(voice_file_id)
                if not tg_bot:
                    logger.error("No bot available to download voice note %s", voice_file_id)
                    return

                file = await asyncio.wait_for(
                    tg_bot.get_file(voice_file_id),
                    timeout=self.download_timeout,
                )
                await asyncio.wait_for(
                    file.download_to_drive(custom_path=voice_path),
                    timeout=self.download_timeout,
                )

                if storage.prune_if_empty(voice_path):
                    logger.warning("Rejected/pruned 0-byte voice note: %s", voice_path)
                    error_msg = "⚠️ Audio voice note is empty (0-byte)."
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

                envelope = await self._resolve_context_envelope(
                    message=message,
                    chat_id=chat_id,
                    thread_id=thread_id,
                    user_message_id=user_message_id,
                )
                reply_ctx: Optional[str] = None
                if envelope and getattr(config, "INJECT_REPLY_CONTEXT", True):
                    reply_ctx = _extract_reply_context_safe(message, tg_bot)

                directive = self.directive_tracker.consume_pending(chat_id, thread_id)
                prompt = _assemble_prompt(
                    transcribed_text,
                    envelope=envelope,
                    reply_ctx=reply_ctx,
                    directive=directive,
                )

                ingested = IngestedPrompt(
                    chat_id=chat_id,
                    thread_id=thread_id,
                    user_message_id=user_message_id,
                    prompt=prompt,
                    files=(),
                    bot=tg_bot,
                )
                await self.on_ingested(ingested)
            except (asyncio.TimeoutError, TimeoutError) as exc:
                logger.warning(
                    "Timeout downloading voice note %s: %s", voice_file_id, exc
                )
                error_msg = "❌ Failed to download audio (timeout)."
                if status_msg:
                    await self._safe_edit_text(status_msg, error_msg)
                else:
                    await self._safe_reply_text(message, error_msg)
            except Exception as exc:
                logger.error("Failed to transcribe voice: %s", exc)
                error_msg = f"❌ Failed to transcribe audio: `{exc}`"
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
                storage = await self.resolve_topic_storage(chat_id, thread_id)
            except Exception as exc:
                logger.error("Failed to resolve storage for document: %s", exc)
                await self._safe_reply_text(
                    message,
                    "⚠️ Target project workspace is inaccessible or invalid.",
                )
                await set_reaction(tg_bot, chat_id, user_message_id, None)
                return

            try:
                target_path = storage.resolve_safe_path(doc.file_name, doc.file_id)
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
                message=message,
                storage=storage,
            )
            return

        # 4. Single Photo
        if getattr(message, "photo", None):
            photos = message.photo
            if not photos:
                return
            photo = photos[-1]
            try:
                storage = await self.resolve_topic_storage(chat_id, thread_id)
            except Exception as exc:
                logger.error("Failed to resolve storage for photo: %s", exc)
                await self._safe_reply_text(
                    message,
                    "⚠️ Target project workspace is inaccessible or invalid.",
                )
                await set_reaction(tg_bot, chat_id, user_message_id, None)
                return

            target_path = storage.get_photo_path(photo.file_id)

            await self._download_and_dispatch_single(
                file_id=photo.file_id,
                target_path=target_path,
                item_type="photo",
                caption_raw=getattr(message, "caption", None),
                chat_id=chat_id,
                thread_id=thread_id,
                user_message_id=user_message_id,
                tg_bot=tg_bot,
                message=message,
                storage=storage,
            )
            return

        # 4. Text Message
        if getattr(message, "text", None) is not None:
            raw_text = getattr(message, "text", "")
            prompt = normalize_command(str(raw_text).strip())
            if not prompt:
                return

            envelope = await self._resolve_context_envelope(
                message=message,
                chat_id=chat_id,
                thread_id=thread_id,
                user_message_id=user_message_id,
            )
            reply_ctx = None
            if envelope and getattr(config, "INJECT_REPLY_CONTEXT", True):
                reply_ctx = _extract_reply_context_safe(message, tg_bot)

            directive = self.directive_tracker.consume_pending(chat_id, thread_id)
            prompt = _assemble_prompt(prompt, envelope=envelope, reply_ctx=reply_ctx, directive=directive)

            ingested = IngestedPrompt(
                chat_id=chat_id,
                thread_id=thread_id,
                user_message_id=user_message_id,
                prompt=prompt,
                files=(),
                bot=tg_bot,
            )
            await self.on_ingested(ingested)
            return
