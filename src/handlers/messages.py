from __future__ import annotations

from pathlib import Path
import time
from typing import Any

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Message, Update
from telegram.error import NetworkError, TelegramError, TimedOut
from telegram.ext import ContextTypes

from .. import config, db
from ..auth import check_auth
from ..intake import IngestedPrompt, MessageIntake
from ..presentation import deliver_text, safe_reply, set_reaction
from ..tasks import topic_queue

ROOT_ORIENTATION_NOTICE: str = (
    "💡 Anda berada di tab Overview / All (Root).\n"
    "Untuk mulai berinteraksi dengan asisten, silakan buka salah satu Topik yang ada atau buat topik baru dengan /new [judul]."
)
ROOT_GUIDANCE_DEBOUNCE_SECONDS: float = 30.0

_root_guidance_debounce: dict[tuple[int, int], float] = {}


def clear_root_guidance_debounce() -> None:
    """Clear in-memory debounce tracking for test isolation."""
    _root_guidance_debounce.clear()


__all__ = [
    "ROOT_ORIENTATION_NOTICE",
    "clear_root_guidance_debounce",
    "get_intake",
    "intake",
    "is_threaded_mode",
    "message_router",
    "send_long_message",
]

send_long_message = deliver_text
_send_long_message = deliver_text


async def _on_ingested(prompt: IngestedPrompt) -> None:
    await topic_queue.dispatch(prompt)


intake: MessageIntake = MessageIntake(uploads_dir=config.UPLOADS_DIR, on_ingested=_on_ingested)


def get_intake() -> MessageIntake:
    target_dir = Path(config.UPLOADS_DIR).resolve()
    if intake.uploads_dir != target_dir:
        intake.uploads_dir = target_dir
    return intake


def is_threaded_mode(bot: object | None = None, chat: object | None = None) -> bool:
    if chat is None:
        return False
    try:
        is_forum = False
        chat_dict = getattr(chat, "__dict__", {})
        if hasattr(type(chat), "is_forum") or "is_forum" in chat_dict:
            is_forum = chat.is_forum is True  # type: ignore[attr-defined]  # Dynamic introspection of chat forum capability
        elif hasattr(chat, "is_forum"):
            is_forum = getattr(chat, "is_forum", False) is True

        if is_forum:
            return True

        if bot is None:
            return False

        has_topics = False
        bot_dict = getattr(bot, "__dict__", {})
        if hasattr(type(bot), "has_topics_enabled") or "has_topics_enabled" in bot_dict:
            has_topics = bot.has_topics_enabled is True  # type: ignore[attr-defined]  # Dynamic introspection of bot capabilities
        elif hasattr(bot, "has_topics_enabled"):
            has_topics = getattr(bot, "has_topics_enabled", False) is True

        if not has_topics:
            inner_bot = None
            if hasattr(type(bot), "bot") or "bot" in bot_dict:
                inner_bot = bot.bot  # type: ignore[attr-defined]  # Dynamic introspection of inner bot instance
            elif hasattr(bot, "bot"):
                inner_bot = getattr(bot, "bot", None)

            if inner_bot is not None:
                inner_dict = getattr(inner_bot, "__dict__", {})
                if hasattr(type(inner_bot), "has_topics_enabled") or "has_topics_enabled" in inner_dict:
                    has_topics = inner_bot.has_topics_enabled is True  # type: ignore[attr-defined]  # Dynamic introspection of inner bot capabilities
                elif hasattr(inner_bot, "has_topics_enabled"):
                    has_topics = getattr(inner_bot, "has_topics_enabled", False) is True

        chat_type = None
        if hasattr(type(chat), "type") or "type" in chat_dict:
            chat_type = chat.type  # type: ignore[attr-defined]  # Dynamic introspection of chat type
        elif hasattr(chat, "type"):
            chat_type = getattr(chat, "type", None)

        if chat_type == "private":
            return getattr(config, "ALLOW_DM_TOPICS", False) is True and bool(has_topics)

        if chat_type is None and not is_forum:
            return False

        return bool(has_topics)
    except Exception as exc:
        config.logger.warning("Failed to introspect threaded mode capabilities: %s", exc)
        return False


async def _deliver_root_orientation_notice(msg: Message, bot: Any, chat_id: int) -> None:
    keyboard = [
        [InlineKeyboardButton("🚀 Buat Topik Baru", callback_data="create_topic")]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    try:
        if isinstance(msg, Message) and getattr(msg, "_bot", None) is None and bot is not None:
            try:
                msg.set_bot(bot)
            except Exception:
                pass

        sent = False
        if hasattr(msg, "reply_text"):
            try:
                delivery_result = await safe_reply(
                    msg, ROOT_ORIENTATION_NOTICE, reply_markup=reply_markup
                )
                if delivery_result is not None:
                    sent = True
            except (NetworkError, TimedOut):
                raise
            except Exception:
                sent = False
        if not sent and bot and hasattr(bot, "send_message"):
            await bot.send_message(
                chat_id=chat_id,
                text=ROOT_ORIENTATION_NOTICE,
                reply_markup=reply_markup,
            )
            sent = True
        elif not sent:
            config.logger.warning("Failed to deliver active guidance orientation notice: delivery unconfirmed")
    except (TelegramError, NetworkError, TimedOut, Exception) as exc:
        config.logger.warning("Failed to deliver active guidance orientation notice: %s", exc)


async def message_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message or not update.effective_chat:
        return
    msg = update.message
    if msg.forum_topic_created or msg.forum_topic_edited or msg.forum_topic_closed:
        return
    try:
        chat_id = update.effective_chat.id
    except Exception:
        chat_id = getattr(msg.chat, "id", 0) if msg.chat else 0
    raw_thread_id = getattr(msg, "message_thread_id", None)
    if raw_thread_id is None:
        thread_id = 0
    else:
        try:
            thread_id = int(raw_thread_id)
        except (ValueError, TypeError):
            thread_id = 0
    bot = None
    if context is not None:
        try:
            bot = getattr(context, "bot", None)
        except Exception:
            bot = None

    chat = update.effective_chat
    try:
        is_threaded = is_threaded_mode(bot, chat)
    except Exception as exc:
        config.logger.warning("Failed to introspect threaded mode capabilities: %s", exc)
        is_threaded = False

    chat_type = None
    is_forum = False
    if chat is not None:
        chat_dict = getattr(chat, "__dict__", {})
        if hasattr(type(chat), "type") or "type" in chat_dict:
            try:
                chat_type = chat.type  # type: ignore[attr-defined]
            except Exception:
                chat_type = None
        elif hasattr(chat, "type"):
            try:
                chat_type = getattr(chat, "type", None)
            except Exception:
                chat_type = None

        if hasattr(type(chat), "is_forum") or "is_forum" in chat_dict:
            try:
                is_forum = chat.is_forum is True  # type: ignore[attr-defined]
            except Exception:
                is_forum = False
        elif hasattr(chat, "is_forum"):
            try:
                is_forum = getattr(chat, "is_forum", False) is True
            except Exception:
                is_forum = False

    if (chat_type == "private" and not is_threaded) or (chat_type is None and not is_threaded):
        thread_id = 0
        raw_thread_id = None

    if is_threaded and thread_id == 0 and is_forum:
        if raw_thread_id is not None or getattr(msg, "media_group_id", None):
            return
        sender_chat = getattr(msg, "sender_chat", None)
        sender_chat_id = sender_chat.id if sender_chat else 0
        user_id = (
            update.effective_user.id
            if update.effective_user
            else (msg.from_user.id if msg.from_user else sender_chat_id)
        )
        debounce_key = (chat_id, user_id)
        now = time.monotonic()
        last_time = _root_guidance_debounce.get(debounce_key)
        if last_time is not None and (now - last_time) < ROOT_GUIDANCE_DEBOUNCE_SECONDS:
            return
        if len(_root_guidance_debounce) > 1000:
            expired = [
                k
                for k, ts in _root_guidance_debounce.items()
                if now - ts >= ROOT_GUIDANCE_DEBOUNCE_SECONDS
            ]
            for k in expired:
                _root_guidance_debounce.pop(k, None)
        _root_guidance_debounce[debounce_key] = now
        try:
            await _deliver_root_orientation_notice(msg, bot, chat_id)
        except (TelegramError, NetworkError, TimedOut, Exception) as exc:
            config.logger.warning("Failed to deliver active guidance orientation notice: %s", exc)
        return

    await set_reaction(bot, chat_id, msg.message_id, "⚡")
    if not await db.get_topic(chat_id, thread_id):
        name = "General" if thread_id == 0 else f"Topic-{thread_id}"
        await db.save_topic(
            chat_id=chat_id,
            thread_id=thread_id,
            topic_name=name,
            workspace_path=str(config.PROJECT_DIR),
            conversation_id=None,
            model=config.DEFAULT_MODEL,
            last_synced_step_index=0,
        )
        config.logger.info(
            "Auto-registered topic %d for project %s", thread_id, config.PROJECT_DIR.name
        )
    try:
        await get_intake().handle_message(msg, bot)
    except Exception as exc:
        config.logger.error("Unhandled error during message intake: %s", exc)
        await set_reaction(bot, chat_id, msg.message_id, None)
        raise
