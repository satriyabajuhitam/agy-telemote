"""
Presentation Module (`src/presentation.py`)

Outbound delivery adapters translating Turn execution progress into Telegram
topics, status bubbles, reactions, and document uploads.
"""

from __future__ import annotations

import asyncio
import contextlib
import html
import inspect
import logging
import math
from pathlib import Path
import re
import time
from typing import Any, Awaitable, Callable, NamedTuple, Optional, TypeVar

import httpx
from telegram import ReactionTypeEmoji
from telegram import error as tg_error
from telegram._utils.types import ReplyMarkup
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, Forbidden, NetworkError, RetryAfter, TelegramError, TimedOut

from . import config, db
from .formatting import (
    _strip_md,
    markdown_to_telegram_html,
    subdivide_html_chunks,
)
from .turn_runner import ProgressSink

logger = logging.getLogger("agy_telemote.presentation")

T = TypeVar("T")

__all__ = [
    "EMERGENCY_ROOT_FALLBACK_PREFIX",
    "MAX_RETRIES",
    "MAX_STATUS_LENGTH",
    "MAX_TELEGRAM_DOC_SIZE",
    "TelegramProgressSink",
    "TopicSyncResult",
    "_emergency_root_fallback",
    "deliver_markdown_message",
    "deliver_text",
    "get_retry_delay",
    "safe_edit_message_text",
    "safe_reply",
    "set_reaction",
    "sync_topic_title",
    "truncate_topic_title",
]

MAX_RETRIES: int = 3
MAX_STATUS_LENGTH: int = 4000
MAX_TELEGRAM_DOC_SIZE: int = 50 * 1024 * 1024  # 50MB Telegram Bot API upload limit

EMERGENCY_ROOT_FALLBACK_PREFIX: str = (
    "⚠️ [Pesan dialihkan ke obrolan utama karena topik tidak ditemukan di server Telegram]\n\n"
)


def _is_thread_not_found_error(exc: Exception) -> bool:
    """Returns True if exception represents a missing/deleted Telegram forum topic thread."""
    if not isinstance(exc, BadRequest):
        return False
    msg = (getattr(exc, "message", None) or str(exc)).lower()
    return "message thread not found" in msg or "thread not found" in msg



def _is_entity_parse_error(exc: Exception) -> bool:
    """Returns True if exception represents a Telegram parse_mode entity parsing error."""
    if not isinstance(exc, BadRequest):
        return False
    msg = (getattr(exc, "message", None) or str(exc)).lower()
    return any(
        phrase in msg
        for phrase in (
            "parse entities",
            "cant parse entities",
            "can't parse entities",
            "can’t parse entities",
            "unsupported start tag",
            "find end tag",
            "unclosed tag",
        )
    )


def truncate_topic_title(title: Optional[str], max_utf16_units: int = 128) -> str:
    """Truncates a forum topic title to at most max_utf16_units UTF-16 code units
    (where surrogate-pair astral emojis take 2 code units).
    """
    if not title or max_utf16_units <= 0:
        return ""
    stripped = title.strip()
    if not stripped:
        return ""
    return stripped.encode("utf-16-le", errors="surrogatepass")[: int(max_utf16_units) * 2].decode(
        "utf-16-le", errors="ignore"
    )


def get_retry_delay(exc: Exception) -> float:
    """Extracts seconds from a Telegram RetryAfter exception, supporting numeric values,
    datetime.timedelta objects, and falling back to parameters.retry_after.
    """
    ra = getattr(exc, "retry_after", None)
    if ra is None:
        params = getattr(exc, "parameters", None)
        if params is not None:
            ra = getattr(params, "retry_after", None)
    if ra is None:
        return 1.0
    if hasattr(ra, "total_seconds"):
        try:
            val = float(ra.total_seconds())
        except (TypeError, ValueError):
            return 1.0
    else:
        try:
            val = float(ra)
        except (TypeError, ValueError):
            return 1.0
    if math.isnan(val) or math.isinf(val) or val <= 0:
        return 1.0
    return val


class TopicSyncResult(NamedTuple):
    success: bool
    message: str


async def _persist_topic_title(
    chat_id: int,
    thread_id: int,
    title: str,
    db_path: Optional[Path] = None,
) -> None:
    topic = await db.get_topic(chat_id, thread_id, db_path=db_path)
    if topic:
        await db.save_topic(
            chat_id=chat_id,
            thread_id=thread_id,
            topic_name=title,
            workspace_path=topic.get("workspace_path"),
            conversation_id=topic.get("conversation_id"),
            model=topic.get("model", config.DEFAULT_MODEL),
            last_synced_step_index=topic.get("last_synced_step_index"),
            effort=topic.get("effort"),
            db_path=db_path,
        )
    else:
        await db.save_topic(
            chat_id=chat_id,
            thread_id=thread_id,
            topic_name=title,
            model=config.DEFAULT_MODEL,
            db_path=db_path,
        )


async def sync_topic_title(
    chat_id: int,
    thread_id: int,
    title: str,
    bot: Optional[Any] = None,
    db_path: Optional[Path] = None,
) -> TopicSyncResult:
    """Synchronizes topic title across local SQLite database and Telegram forum topic tabs."""
    safe_title = title.replace("`", "")

    old_topic = await db.get_topic(chat_id, thread_id, db_path=db_path)
    old_title = old_topic.get("topic_name") if old_topic else None

    try:
        await _persist_topic_title(chat_id, thread_id, title, db_path)
    except Exception as e:
        config.logger.error(
            "Database error saving topic title for chat %s thread %s: %s", chat_id, thread_id, e
        )
        return TopicSyncResult(
            False,
            "⚠️ Failed to update topic title due to a database error. Please try again.",
        )

    if thread_id > 0 and bot is not None:
        try:
            edit_fn = getattr(bot, "edit_forum_topic", None)
            if callable(edit_fn):
                res = edit_fn(chat_id, thread_id, name=title)
                if inspect.isawaitable(res):
                    res = await res
                if res is False:
                    config.logger.warning(
                        "Failed to rename forum topic %d in chat %d: Telegram API returned False",
                        thread_id,
                        chat_id,
                    )
                    if old_title:
                        try:
                            await _persist_topic_title(chat_id, thread_id, old_title, db_path)
                        except Exception:
                            pass
                    else:
                        try:
                            await db.delete_topic(chat_id, thread_id, db_path=db_path)
                        except Exception:
                            pass
                    return TopicSyncResult(
                        False,
                        "⚠️ Failed to update topic title in Telegram.",
                    )
        except RetryAfter as exc:
            delay = max(1, int(math.ceil(get_retry_delay(exc))))
            config.logger.warning(
                "Rate-limited editing forum topic %d in chat %d: retry in %ds",
                thread_id,
                chat_id,
                delay,
            )
            return TopicSyncResult(
                False,
                f"⏳ Telegram rate limit reached. Local topic title updated to `{safe_title}`, but please wait {delay}s before updating Telegram tab visual title again.",
            )
        except (Forbidden, BadRequest) as exc:
            config.logger.warning(
                "Failed to rename forum topic %d in chat %d due to permissions: %s",
                thread_id,
                chat_id,
                exc,
            )
            return TopicSyncResult(
                False,
                f"⚠️ Local topic title updated to `{safe_title}`, but Telegram tab renaming failed due to permissions.",
            )
        except (NetworkError, TimedOut, httpx.RequestError, TimeoutError, OSError) as exc:
            config.logger.warning(
                "Network error or timeout renaming forum topic %d in chat %d: %s",
                thread_id,
                chat_id,
                exc,
            )
            return TopicSyncResult(
                False,
                f"⚠️ Local topic title saved locally as `{safe_title}`, but Telegram API synchronization timed out.",
            )
        except tg_error.TelegramError as exc:
            config.logger.warning(
                "Failed to rename forum topic %d in chat %d due to permissions: %s",
                thread_id,
                chat_id,
                exc,
            )
            return TopicSyncResult(
                False,
                f"⚠️ Local topic title updated to `{safe_title}`, but Telegram tab renaming failed due to permissions.",
            )
        except Exception as exc:
            config.logger.warning(
                "Unexpected error renaming forum topic %d in chat %d: %s",
                thread_id,
                chat_id,
                exc,
            )
            return TopicSyncResult(
                False,
                f"⚠️ Local topic title updated to `{safe_title}`, but Telegram tab renaming failed.",
            )

    hint = ""
    if thread_id > 0:
        hint = " (if your Telegram app still displays the old title, switch topics or reopen the chat to refresh Telegram's cache)"
    return TopicSyncResult(
        True,
        f"🏷️ Topic title updated to {safe_title}{hint}",
    )


async def _execute_with_retry(
    op: Callable[..., Any],
    *args: Any,
    context_name: str = "Telegram call",
    max_retries: int = MAX_RETRIES,
    **kwargs: Any,
) -> Any:
    """Executes an async Telegram Bot API operation with bounded RetryAfter backoff."""
    for attempt in range(max_retries + 1):
        try:
            res = op(*args, **kwargs)
            if inspect.isawaitable(res):
                return await res
            return res
        except RetryAfter as e:
            if attempt >= max_retries:
                logger.warning(
                    "%s exhausted %d retries on RetryAfter",
                    context_name,
                    max_retries,
                )
                raise
            delay = get_retry_delay(e)
            logger.warning(
                "Telegram Flood Control in %s: sleep %.1fs (attempt %d/%d)",
                context_name,
                delay,
                attempt + 1,
                max_retries,
            )
            await asyncio.sleep(delay)
    raise RuntimeError("Unreachable")


def _subdivide_chunk(chunk: str) -> list[str]:
    """Subdivide chunk if raw text > 4000 or rendered HTML > 4000 with tag balancing."""
    html_text = markdown_to_telegram_html(chunk)
    return subdivide_html_chunks(html_text, max_chunk_size=4000)


def _html_to_plain_text(html_text: str) -> str:
    """Converts a Telegram HTML chunk to clean plain text without data loss,
    preserving link targets and unescaping all HTML entities.
    """
    def _link_replace(m: re.Match[str]) -> str:
        url = m.group(1).strip()
        label = m.group(2).strip()
        if not label or label == url:
            return url
        return f"{label} ({url})"

    text_with_links = re.sub(
        r'<a\s+(?:[^>]*?\s+)?href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
        _link_replace,
        html_text,
        flags=re.DOTALL | re.IGNORECASE,
    )
    no_tags = re.sub(r"<[^>]+>", "", text_with_links)
    clean_md = _strip_md(no_tags)
    return html.unescape(clean_md)


async def _emergency_root_fallback(
    bot_or_context: Any,
    chat_id: int,
    send_thread_id: Optional[int],
    text: str,
    sent_messages: Optional[list[Any]] = None,
    chunk_size: int = 2800,
    reply_markup: ReplyMarkup | None = None,
) -> list[Any]:
    """Activates emergency fallback delivery to the root chat when a forum topic thread is missing/deleted."""
    prior_sent = list(sent_messages) if sent_messages else []
    logger.warning(
        "Thread %s not found in chat %s; activating emergency root fallback",
        send_thread_id,
        chat_id,
    )
    fallback_text = (
        text
        if text.startswith(EMERGENCY_ROOT_FALLBACK_PREFIX)
        else f"{EMERGENCY_ROOT_FALLBACK_PREFIX}{text}"
    )
    try:
        root_msgs = await deliver_text(
            bot_or_context=bot_or_context,
            chat_id=chat_id,
            thread_id=None,
            text=fallback_text,
            chunk_size=chunk_size,
            reply_markup=reply_markup,
        )
        return prior_sent + root_msgs
    except Exception as fallback_err:
        logger.error(
            "Emergency root fallback delivery failed in chat %s: %s",
            chat_id,
            fallback_err,
        )
        return prior_sent


async def deliver_text(
    bot_or_context: Any,
    chat_id: int,
    thread_id: Optional[int],
    text: str,
    chunk_size: int = 2800,
    reply_markup: ReplyMarkup | None = None,
) -> list[Any]:
    """Splits markdown text into clean Telegram HTML chunks, repairs tags,
    and delivers them sequentially with 3-attempt RetryAfter backoff and
    plain-text BadRequest fallback.
    """
    if not text or not text.strip():
        return []

    bot = (
        bot_or_context
        if hasattr(bot_or_context, "send_message")
        else getattr(bot_or_context, "bot", bot_or_context)
    )
    if not bot or not hasattr(bot, "send_message"):
        logger.error("deliver_text called without valid bot or send_message capability")
        return []

    send_thread_id = thread_id if thread_id and thread_id > 0 else None

    html_text = markdown_to_telegram_html(text)
    if not html_text or not html_text.strip():
        return []

    effective_chunk_size = min(chunk_size, 4000) if chunk_size > 0 else 4000
    all_sub_chunks = subdivide_html_chunks(html_text, max_chunk_size=effective_chunk_size)

    sent_messages: list[Any] = []

    async def _handle_emergency_fallback() -> list[Any]:
        remaining_text = (
            text if not sent_messages else _html_to_plain_text("\n\n".join(all_sub_chunks[idx:]))
        )
        return await _emergency_root_fallback(
            bot_or_context=bot,
            chat_id=chat_id,
            send_thread_id=send_thread_id,
            text=remaining_text,
            sent_messages=sent_messages,
            chunk_size=chunk_size,
            reply_markup=reply_markup,
        )


    for idx, sc_html in enumerate(all_sub_chunks):
        is_last = idx == len(all_sub_chunks) - 1
        try_html = len(sc_html) <= 4096
        html_sent = False

        if try_html:
            try:
                kwargs: dict[str, Any] = {
                    "chat_id": chat_id,
                    "message_thread_id": send_thread_id,
                    "text": sc_html,
                    "parse_mode": ParseMode.HTML,
                    "context_name": "deliver_text",
                }
                if is_last and reply_markup is not None:
                    kwargs["reply_markup"] = reply_markup
                msg = await _execute_with_retry(
                    bot.send_message,
                    **kwargs,
                )
                sent_messages.append(msg)
                html_sent = True
            except RetryAfter:
                return sent_messages
            except BadRequest as e:
                if send_thread_id is not None and _is_thread_not_found_error(e):
                    return await _handle_emergency_fallback()
                err_msg = (getattr(e, "message", None) or str(e)).lower()
                if (
                    "chat not found" in err_msg
                    or "user not found" in err_msg
                    or "bot was blocked" in err_msg
                ):
                    logger.error("deliver_text target not reachable: %s", e)
                    return sent_messages
                logger.warning(
                    "HTML send failed with BadRequest (%s), falling back to plain text", e
                )
            except (TimedOut, NetworkError) as e:
                logger.error("deliver_text send failed with network error: %s", e)
                return sent_messages
            except Exception as e:
                logger.warning("HTML send failed (%s), falling back to plain text", e)

        if not html_sent:
            clean_fallback = _html_to_plain_text(sc_html) or sc_html
            if not clean_fallback.strip():
                clean_fallback = sc_html
            fallback_parts: list[str] = [
                clean_fallback[i : i + 4000]
                for i in range(0, len(clean_fallback), 4000)
                if clean_fallback[i : i + 4000].strip()
            ]
            if not fallback_parts:
                fallback_parts = [clean_fallback]

            for fb_idx, part in enumerate(fallback_parts):
                is_fb_last = is_last and (fb_idx == len(fallback_parts) - 1)
                try:
                    fb_kwargs: dict[str, Any] = {
                        "chat_id": chat_id,
                        "message_thread_id": send_thread_id,
                        "text": part,
                        "parse_mode": None,
                        "context_name": "deliver_text fallback",
                    }
                    if is_fb_last and reply_markup is not None:
                        fb_kwargs["reply_markup"] = reply_markup
                    msg = await _execute_with_retry(
                        bot.send_message,
                        **fb_kwargs,
                    )
                    sent_messages.append(msg)
                except RetryAfter:
                    return sent_messages
                except BadRequest as e:
                    if send_thread_id is not None and _is_thread_not_found_error(e):
                        return await _handle_emergency_fallback()
                    logger.error("deliver_text plain fallback send failed: %s", e)
                    return sent_messages
                except (TimedOut, NetworkError) as e:
                    logger.error("deliver_text fallback send failed with network error: %s", e)
                    return sent_messages
                except Exception as e:
                    logger.error("deliver_text plain fallback send failed: %s", e)
                    return sent_messages

    return sent_messages


deliver_markdown_message = deliver_text


async def safe_reply(
    message: Any,
    text: str,
    parse_mode: Optional[str] = ParseMode.MARKDOWN,
    reply_markup: Any = None,
) -> Optional[Any]:
    """Resilient reply helper for Telegram Message objects.
    Attempts delivery with the requested parse_mode (default: MARKDOWN);
    upon BadRequest, automatically strips formatting characters and retries
    with parse_mode=None while preserving reply_markup.
    Handles RetryAfter with bounded asynchronous backoff.
    """
    if not message or not text:
        return None

    try:
        return await _execute_with_retry(
            message.reply_text,
            text,
            parse_mode=parse_mode,
            reply_markup=reply_markup,
            context_name="safe_reply",
        )
    except RetryAfter:
        return None
    except BadRequest as e:
        if parse_mode is not None:
            clean_text = _strip_md(text) or text
            try:
                return await _execute_with_retry(
                    message.reply_text,
                    clean_text,
                    parse_mode=None,
                    reply_markup=reply_markup,
                    context_name="safe_reply fallback",
                )
            except Exception as ex:
                logger.debug("safe_reply plain text fallback failed: %s", ex)
                return None
        else:
            logger.debug("safe_reply failed with BadRequest: %s", e)
            return None
    except Exception as e:
        logger.debug("safe_reply unexpected error: %s", e)
        return None


async def safe_edit_message_text(
    bot: Any,
    chat_id: int,
    message_id: int,
    text: str,
    reply_markup: Any = None,
    parse_mode: Optional[str] = ParseMode.MARKDOWN,
) -> bool:
    """Safely edits an existing message. Suppresses 'message is not modified'
    BadRequest errors. Falls back to plain text on entity parsing errors.
    Handles RetryAfter backoff. Returns True if edited successfully, False otherwise.
    """
    effective_bot = bot if hasattr(bot, "edit_message_text") else getattr(bot, "bot", bot)
    if not effective_bot or not hasattr(effective_bot, "edit_message_text"):
        return False

    try:
        await _execute_with_retry(
            effective_bot.edit_message_text,
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            reply_markup=reply_markup,
            parse_mode=parse_mode,
            context_name="safe_edit_message_text",
        )
        return True
    except RetryAfter:
        return False
    except BadRequest as e:
        err_msg = (getattr(e, "message", None) or str(e)).lower()
        if "message is not modified" in err_msg or "not modified" in err_msg:
            return True
        if (
            "message to edit not found" in err_msg
            or "chat not found" in err_msg
            or "message not found" in err_msg
        ):
            logger.warning("safe_edit_message_text target not found: %s", e)
            return False
        if parse_mode is not None:
            clean_text = _strip_md(text) or text
            try:
                await _execute_with_retry(
                    effective_bot.edit_message_text,
                    chat_id=chat_id,
                    message_id=message_id,
                    text=clean_text,
                    reply_markup=reply_markup,
                    parse_mode=None,
                    context_name="safe_edit_message_text fallback",
                )
                return True
            except RetryAfter:
                return False
            except BadRequest as re_b:
                re_msg = (getattr(re_b, "message", None) or str(re_b)).lower()
                if "message is not modified" in re_msg or "not modified" in re_msg:
                    return True
                if (
                    "message to edit not found" in re_msg
                    or "chat not found" in re_msg
                    or "message not found" in re_msg
                ):
                    logger.warning("safe_edit_message_text fallback target not found: %s", re_b)
                    return False
                logger.debug("safe_edit_message_text plain text fallback BadRequest: %s", re_b)
                return False
            except (TimedOut, NetworkError) as ne:
                logger.warning("safe_edit_message_text plain text fallback network error: %s", ne)
                return False
            except Exception as ex:
                logger.debug("safe_edit_message_text plain text fallback error: %s", ex)
                return False
        else:
            logger.warning("safe_edit_message_text failed with BadRequest: %s", e)
            return False
    except (TimedOut, NetworkError) as e:
        logger.warning("safe_edit_message_text network error: %s", e)
        return False
    except Exception as e:
        logger.debug("safe_edit_message_text unexpected error: %s", e)
        return False


async def set_reaction(
    bot: Any,
    chat_id: int,
    message_id: Optional[int],
    emoji: Optional[str] = "👍",
) -> bool:
    """Safely sets or clears emoji reactions on a message.
    Inspects bot capabilities, handles both direct bot and wrapped Application contexts,
    and suppresses missing permissions or unsupported emoji exceptions.
    """
    if not bot or not message_id or not chat_id:
        return False
    reaction = [ReactionTypeEmoji(emoji=emoji)] if emoji else []
    try:
        fn = getattr(bot, "set_message_reaction", None)
        if not callable(fn) and hasattr(bot, "bot"):
            fn = getattr(bot.bot, "set_message_reaction", None)
        if callable(fn):
            res = fn(chat_id=chat_id, message_id=message_id, reaction=reaction)
            if inspect.isawaitable(res):
                await res
            return True
        return False
    except Exception as e:
        logger.debug("Failed setting Telegram reaction: %s", e)
        return False


class TelegramProgressSink(ProgressSink):
    """Production ProgressSink adapter connecting TurnRunner to Telegram Bot API.

    Translates turn execution lifecycle events (heartbeats, status updates,
    artifacts, milestones, completions, and errors) into Telegram messages,
    reactions, document uploads, and typing indicators.
    """

    def __init__(
        self,
        bot: Any,
        chat_id: int,
        thread_id: Optional[int] = None,
        status_msg_id: Optional[int] = None,
        user_message_id: Optional[int] = None,
        debounce_interval: float = 0.8,
        delivery_fn: Optional[Callable[..., Awaitable[list[Any]]]] = None,
    ) -> None:
        self.bot = bot
        self.chat_id = chat_id
        self.thread_id = thread_id
        self.send_thread_id = thread_id if thread_id and thread_id > 0 else None
        self.status_msg_id = status_msg_id
        self.user_message_id = user_message_id
        self.debounce_interval = debounce_interval
        self._custom_delivery_fn = delivery_fn

        self._last_typing_time: float = 0.0
        self._last_edit_time: float = 0.0
        self._last_status_text: str = ""
        self._pending_status_text: Optional[str] = None
        self._debounce_task: Optional[asyncio.Task[None]] = None
        self._has_delivered_milestone: bool = False
        self._typing_suppressed: bool = False

    @property
    def delivery_fn(self) -> Any:
        """Outbound text delivery callable (defaults to deliver_text)."""
        return self._custom_delivery_fn or deliver_text

    async def on_milestone(self, text: str) -> bool:
        """Deliver intermediate milestone content to Telegram."""
        if not text or not text.strip():
            return False
        await self._safe_delete_status()
        try:
            sent = await self.delivery_fn(self.bot, self.chat_id, self.send_thread_id, text)
            if sent == [] or sent is False:
                logger.warning("Milestone delivery produced no delivered messages")
                self._typing_suppressed = False
                return False
            self._has_delivered_milestone = True
            self._typing_suppressed = True
            return True
        except Exception as e:
            logger.warning("Gagal mengirim milestone Telegram: %s", e)
            self._typing_suppressed = False
            return False

    async def _safe_set_reaction(self, emoji: Optional[str] = "👍") -> bool:
        """Safely set or clear emoji reactions on the user's prompt message."""
        if self.user_message_id:
            return await set_reaction(self.bot, self.chat_id, self.user_message_id, emoji)
        return False

    async def _safe_cancel_debounce(self) -> None:
        """Cancel and await any running debounce task, clearing pending status text."""
        self._pending_status_text = None
        if self._debounce_task and not self._debounce_task.done():
            self._debounce_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._debounce_task
        self._debounce_task = None

    async def _safe_delete_status(self) -> None:
        """Cancel any pending status debounce task and delete ephemeral status message."""
        self._typing_suppressed = False
        await self._safe_cancel_debounce()
        msg_id = self.status_msg_id
        self.status_msg_id = None
        if msg_id:
            try:
                effective_bot = (
                    self.bot
                    if hasattr(self.bot, "delete_message")
                    else getattr(self.bot, "bot", self.bot)
                )
                if hasattr(effective_bot, "delete_message"):
                    res = effective_bot.delete_message(
                        chat_id=self.chat_id, message_id=msg_id
                    )
                    if inspect.isawaitable(res):
                        await res
            except Exception as e:
                logger.debug("Failed deleting ephemeral status message %s: %s", msg_id, e)

    async def on_heartbeat(self) -> None:
        """Send typing action if at least 4 seconds have elapsed since last signal."""
        if self._typing_suppressed:
            return
        now = time.time()
        if now - self._last_typing_time < 4.0:
            return
        self._last_typing_time = now
        try:
            effective_bot = (
                self.bot
                if hasattr(self.bot, "send_chat_action")
                else getattr(self.bot, "bot", self.bot)
            )
            if hasattr(effective_bot, "send_chat_action"):
                res = effective_bot.send_chat_action(
                    chat_id=self.chat_id,
                    message_thread_id=self.send_thread_id,
                    action=ChatAction.TYPING,
                )
                if inspect.isawaitable(res):
                    await res
        except (NetworkError, TimedOut) as e:
            logger.debug("Heartbeat typing action network error: %s", e)
        except Exception as e:
            logger.debug("Typing action failed: %s", e)

    async def on_status(self, text: Optional[str]) -> None:
        """Update ephemeral status message, debouncing frequent rapid edits."""
        if not text or not text.strip():
            return

        self._typing_suppressed = False

        if self.status_msg_id is None:
            effective_bot = (
                self.bot
                if hasattr(self.bot, "send_message")
                else getattr(self.bot, "bot", self.bot)
            )
            if not effective_bot or not hasattr(effective_bot, "send_message"):
                logger.warning("No effective bot available to send initial status message")
                return
            try:
                res = effective_bot.send_message(
                    chat_id=self.chat_id,
                    message_thread_id=self.send_thread_id,
                    text=text[:MAX_STATUS_LENGTH],
                    parse_mode=None,
                )
                msg = await res if inspect.isawaitable(res) else res
                if msg and hasattr(msg, "message_id"):
                    self.status_msg_id = msg.message_id
                    self._last_status_text = text
                    self._last_edit_time = time.time()
            except (TimedOut, NetworkError) as e:
                logger.warning("Initial status creation failed due to network error: %s", e)
            except TelegramError as e:
                logger.warning("Initial status creation failed due to Telegram error: %s", e)
            except Exception as e:
                logger.warning("Initial status creation failed: %s", e)
            return

        if text == self._pending_status_text or (
            self._pending_status_text is None and text == self._last_status_text
        ):
            return

        now = time.time()
        elapsed = now - self._last_edit_time
        if elapsed >= self.debounce_interval:
            await self._safe_cancel_debounce()
            self._last_status_text = text
            self._last_edit_time = now
            await self._edit_status_text(text)
        else:
            self._pending_status_text = text
            if self._debounce_task is None or self._debounce_task.done():

                async def _do_debounce(delay: float) -> None:
                    try:
                        await asyncio.sleep(delay)
                        while (
                            self._pending_status_text
                            and self._pending_status_text != self._last_status_text
                            and self.status_msg_id
                        ):
                            txt = self._pending_status_text
                            self._pending_status_text = None
                            self._last_status_text = txt
                            self._last_edit_time = time.time()
                            await self._edit_status_text(txt)
                            if (
                                self._pending_status_text
                                and self._pending_status_text != self._last_status_text
                            ):
                                await asyncio.sleep(self.debounce_interval)
                    except asyncio.CancelledError:
                        pass
                    except Exception as e:
                        logger.debug("Debounce status update failed: %s", e)
                    finally:
                        self._debounce_task = None

                self._debounce_task = asyncio.create_task(
                    _do_debounce(max(0.01, self.debounce_interval - elapsed))
                )

    async def _edit_status_text(self, text: str) -> bool:
        """Edit text of existing ephemeral status message with error/flood control handling."""
        if not self.status_msg_id:
            return False
        bounded_text = text[:MAX_STATUS_LENGTH] if len(text) > MAX_STATUS_LENGTH else text
        try:
            return await safe_edit_message_text(
                self.bot,
                self.chat_id,
                self.status_msg_id,
                bounded_text,
                parse_mode=None,
            )
        except (NetworkError, TimedOut) as e:
            logger.warning("Network error editing status message: %s", e)
            return False
        except BadRequest as e:
            err_msg = (getattr(e, "message", None) or str(e)).lower()
            if "message is not modified" in err_msg or "not modified" in err_msg:
                return True
            logger.warning("BadRequest editing status message: %s", e)
            return False
        except Exception as e:
            logger.warning("Error editing status message: %s", e)
            return False

    async def on_artifact(self, path: Path, mime_type: str) -> bool:
        """Upload an artifact document to the Telegram topic."""
        try:
            if not path:
                return False
            p = Path(path)
            if not p.is_file():
                return False
            if p.stat().st_size > MAX_TELEGRAM_DOC_SIZE:
                logger.warning(
                    "Artifact document %s exceeds Telegram 50MB limit (%d bytes), skipping upload",
                    path,
                    p.stat().st_size,
                )
                return False
            effective_bot = (
                self.bot
                if hasattr(self.bot, "send_document")
                else getattr(self.bot, "bot", self.bot)
            )
            with open(p, "rb") as f:
                await effective_bot.send_document(
                    chat_id=self.chat_id,
                    message_thread_id=self.send_thread_id,
                    document=f,
                    caption=f"📄 Artefak: `{p.name}`",
                    parse_mode=ParseMode.MARKDOWN,
                )
            return True
        except (NetworkError, TimedOut, TelegramError) as e:
            logger.error("Telegram API error uploading artifact document %s: %s", path, e)
            return False
        except (PermissionError, OSError) as e:
            logger.warning("Filesystem error reading artifact document %s: %s", path, e)
            return False
        except Exception as e:
            logger.error("Failed to send artifact document %s: %s", path, e)
            return False

    async def on_complete(self, text: str, artifacts: list[str]) -> None:
        """Clean up status bubble, deliver final response, and set completion reaction."""
        await self._safe_delete_status()

        delivery_ok = False
        if text and text.strip():
            try:
                sent = await self.delivery_fn(self.bot, self.chat_id, self.send_thread_id, text)
                if sent is None or sent:
                    delivery_ok = True
                elif sent == [] or sent is False:
                    delivery_ok = False
                    logger.error("Outbound delivery produced no delivered messages")
            except Exception as e:
                logger.error("Outbound delivery failed in on_complete: %s", e)
        elif not artifacts and not self._has_delivered_milestone:
            try:
                effective_bot = (
                    self.bot
                    if hasattr(self.bot, "send_message")
                    else getattr(self.bot, "bot", self.bot)
                )
                if hasattr(effective_bot, "send_message"):
                    await effective_bot.send_message(
                        chat_id=self.chat_id,
                        message_thread_id=self.send_thread_id,
                        text="✅ Done! All instructions completed successfully.",
                    )
                    delivery_ok = True
                else:
                    logger.warning("Bot does not support send_message capability")
            except Exception as e:
                logger.warning("Failed sending default completion message: %s", e)
        else:
            delivery_ok = True

        if delivery_ok:
            self._typing_suppressed = True
            await self._safe_set_reaction("👍")
        else:
            ok = await self._safe_set_reaction("⚠️")
            if not ok:
                await self._safe_set_reaction(None)

    async def on_error(self, error: str) -> None:
        """Clean up status bubble, clear reaction, and deliver error notification."""
        await self._safe_delete_status()
        await self._safe_set_reaction(None)

        clean_err = error.strip() if error else "Agent execution failed."
        err_text = clean_err if clean_err.startswith("⚠️") else f"⚠️ {clean_err}"
        try:
            await self.delivery_fn(self.bot, self.chat_id, self.send_thread_id, err_text)
        except Exception:
            try:
                effective_bot = (
                    self.bot
                    if hasattr(self.bot, "send_message")
                    else getattr(self.bot, "bot", self.bot)
                )
                if hasattr(effective_bot, "send_message"):
                    await effective_bot.send_message(
                        chat_id=self.chat_id,
                        message_thread_id=self.send_thread_id,
                        text=err_text,
                    )
            except Exception:
                pass
        finally:
            self._typing_suppressed = True

    async def cancel(self) -> None:
        """Clean up status bubble and clear reaction upon turn cancellation."""
        self._typing_suppressed = False
        await self._safe_delete_status()
        await self._safe_set_reaction(None)
