"""
Presentation Module (`src/presentation.py`)

Outbound delivery adapters translating Turn execution progress into Telegram
topics, status bubbles, reactions, and document uploads.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import logging
from pathlib import Path
import time
from typing import Any, Optional

from telegram import ReactionTypeEmoji
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, RetryAfter

from .formatting import deliver_markdown_message
from .turn_runner import ProgressSink

logger = logging.getLogger("agy_telemote.presentation")

__all__ = ["TelegramProgressSink"]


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
        delivery_fn: Optional[Any] = None,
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

    @property
    def delivery_fn(self) -> Any:
        """Outbound markdown delivery callable (defaults to deliver_markdown_message)."""
        return self._custom_delivery_fn or deliver_markdown_message

    async def on_milestone(self, text: str) -> bool:
        """Deliver intermediate milestone content to Telegram."""
        if not text:
            return False
        await self._safe_delete_status()
        try:
            await self.delivery_fn(self.bot, self.chat_id, self.thread_id, text)
            self._has_delivered_milestone = True
            return True
        except Exception as e:
            logger.warning("Gagal mengirim milestone Telegram: %s", e)
            return False

    async def _safe_set_reaction(self, emoji: Optional[str] = "✅") -> None:
        """Safely set or clear emoji reactions on the user's prompt message."""
        if not self.bot or not self.user_message_id or not self.chat_id:
            return
        reaction = [ReactionTypeEmoji(emoji=emoji)] if emoji else []
        try:
            fn = getattr(self.bot, "set_message_reaction", None)
            if callable(fn):
                res = fn(chat_id=self.chat_id, message_id=self.user_message_id, reaction=reaction)
                if inspect.isawaitable(res):
                    await res
            elif hasattr(self.bot, "bot") and callable(
                getattr(self.bot.bot, "set_message_reaction", None)
            ):
                res = self.bot.bot.set_message_reaction(
                    chat_id=self.chat_id, message_id=self.user_message_id, reaction=reaction
                )
                if inspect.isawaitable(res):
                    await res
        except Exception as e:
            logger.debug("Failed setting Telegram reaction: %s", e)

    async def _safe_delete_status(self) -> None:
        """Cancel any pending status debounce task and delete ephemeral status message."""
        if self._debounce_task and not self._debounce_task.done():
            self._debounce_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._debounce_task
        if self.status_msg_id:
            try:
                await self.bot.delete_message(chat_id=self.chat_id, message_id=self.status_msg_id)
            except Exception:
                pass
            self.status_msg_id = None

    async def on_heartbeat(self) -> None:
        """Send typing action if at least 4 seconds have elapsed since last signal."""
        now = time.time()
        if now - self._last_typing_time < 4.0:
            return
        self._last_typing_time = now
        try:
            await self.bot.send_chat_action(
                chat_id=self.chat_id,
                message_thread_id=self.send_thread_id,
                action=ChatAction.TYPING,
            )
        except Exception as e:
            logger.debug("Typing action failed: %s", e)

    async def on_status(self, text: str) -> None:
        """Update ephemeral status message, debouncing frequent rapid edits."""
        if not text:
            return

        if self.status_msg_id is None:
            try:
                msg = await self.bot.send_message(
                    chat_id=self.chat_id,
                    message_thread_id=self.send_thread_id,
                    text=text,
                    parse_mode=ParseMode.MARKDOWN,
                )
                self.status_msg_id = msg.message_id
                self._last_status_text = text
                self._last_edit_time = time.time()
            except Exception:
                try:
                    msg = await self.bot.send_message(
                        chat_id=self.chat_id,
                        message_thread_id=self.send_thread_id,
                        text=text.replace("`", "").replace("_", "").replace("*", ""),
                        parse_mode=None,
                    )
                    self.status_msg_id = msg.message_id
                    self._last_status_text = text
                    self._last_edit_time = time.time()
                except Exception as e:
                    logger.debug("Failed sending status message: %s", e)
            return

        if text == self._last_status_text:
            return

        now = time.time()
        elapsed = now - self._last_edit_time
        if elapsed >= self.debounce_interval:
            if self._debounce_task and not self._debounce_task.done():
                self._debounce_task.cancel()
            self._last_status_text = text
            self._last_edit_time = now
            await self._edit_status_text(text)
        else:
            self._pending_status_text = text
            if self._debounce_task is None or self._debounce_task.done():

                async def _do_debounce(delay: float) -> None:
                    try:
                        await asyncio.sleep(delay)
                        if (
                            self._pending_status_text
                            and self._pending_status_text != self._last_status_text
                            and self.status_msg_id
                        ):
                            txt = self._pending_status_text
                            self._last_status_text = txt
                            self._last_edit_time = time.time()
                            await self._edit_status_text(txt)
                    except asyncio.CancelledError:
                        pass

                self._debounce_task = asyncio.create_task(
                    _do_debounce(max(0.05, self.debounce_interval - elapsed))
                )

    async def _edit_status_text(self, text: str) -> None:
        """Edit text of existing ephemeral status message with error/flood control handling."""
        if not self.status_msg_id:
            return
        try:
            await self.bot.edit_message_text(
                chat_id=self.chat_id,
                message_id=self.status_msg_id,
                text=text,
                parse_mode=ParseMode.MARKDOWN,
            )
        except RetryAfter as e:
            ra = getattr(e, "retry_after", 1.0)
            if hasattr(ra, "total_seconds"):
                delay = float(ra.total_seconds())
            else:
                try:
                    delay = float(ra)
                except (TypeError, ValueError):
                    delay = 1.0
            await asyncio.sleep(delay)
        except BadRequest as b_err:
            if "message is not modified" not in str(b_err).lower():
                try:
                    await self.bot.edit_message_text(
                        chat_id=self.chat_id,
                        message_id=self.status_msg_id,
                        text=text.replace("`", "").replace("_", "").replace("*", ""),
                        parse_mode=None,
                    )
                except Exception:
                    pass
        except Exception:
            try:
                await self.bot.edit_message_text(
                    chat_id=self.chat_id,
                    message_id=self.status_msg_id,
                    text=text.replace("`", "").replace("_", "").replace("*", ""),
                    parse_mode=None,
                )
            except Exception:
                pass

    async def on_artifact(self, path: Path, mime_type: str) -> None:
        """Upload an artifact document to the Telegram topic."""
        p = Path(path)
        if not p.is_file():
            return
        try:
            with open(p, "rb") as f:
                await self.bot.send_document(
                    chat_id=self.chat_id,
                    message_thread_id=self.send_thread_id,
                    document=f,
                    caption=f"📄 Artefak: `{p.name}`",
                    parse_mode=ParseMode.MARKDOWN,
                )
        except Exception as e:
            logger.error("Failed to send artifact document %s: %s", p, e)

    async def on_complete(self, text: str, artifacts: list[str]) -> None:
        """Clean up status bubble, set completion reaction, and deliver final response."""
        await self._safe_delete_status()
        await self._safe_set_reaction("✅")

        if text:
            await self.delivery_fn(self.bot, self.chat_id, self.thread_id, text)
        elif not artifacts and not self._has_delivered_milestone:
            try:
                await self.bot.send_message(
                    chat_id=self.chat_id,
                    message_thread_id=self.send_thread_id,
                    text="✅ Beres! Semua instruksi sudah selesai dikerjakan.",
                )
            except Exception as e:
                logger.warning("Failed sending default completion message: %s", e)

    async def on_error(self, error: str) -> None:
        """Clean up status bubble, clear reaction, and deliver error notification."""
        await self._safe_delete_status()
        await self._safe_set_reaction(None)

        err_text = f"⚠️ {error}"
        try:
            await self.delivery_fn(self.bot, self.chat_id, self.thread_id, err_text)
        except Exception:
            try:
                await self.bot.send_message(
                    chat_id=self.chat_id,
                    message_thread_id=self.send_thread_id,
                    text=err_text,
                )
            except Exception:
                pass
