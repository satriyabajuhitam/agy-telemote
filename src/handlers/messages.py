from __future__ import annotations

from pathlib import Path

from telegram import Update
from telegram.ext import ContextTypes

from .. import config, db
from ..auth import check_auth
from ..intake import IngestedPrompt, MessageIntake
from ..presentation import deliver_text, set_reaction
from ..tasks import topic_queue

__all__ = [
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
    if bot is None or chat is None:
        return False
    try:
        has_topics = False
        bot_dict = getattr(bot, "__dict__", {})
        if hasattr(type(bot), "has_topics_enabled") or "has_topics_enabled" in bot_dict:
            has_topics = bot.has_topics_enabled is True
        elif hasattr(bot, "has_topics_enabled"):
            has_topics = getattr(bot, "has_topics_enabled", False) is True

        if not has_topics:
            inner_bot = None
            if hasattr(type(bot), "bot") or "bot" in bot_dict:
                inner_bot = bot.bot
            elif hasattr(bot, "bot"):
                inner_bot = getattr(bot, "bot", None)

            if inner_bot is not None:
                inner_dict = getattr(inner_bot, "__dict__", {})
                if hasattr(type(inner_bot), "has_topics_enabled") or "has_topics_enabled" in inner_dict:
                    has_topics = inner_bot.has_topics_enabled is True
                elif hasattr(inner_bot, "has_topics_enabled"):
                    has_topics = getattr(inner_bot, "has_topics_enabled", False) is True

        is_forum = False
        chat_dict = getattr(chat, "__dict__", {})
        if hasattr(type(chat), "is_forum") or "is_forum" in chat_dict:
            is_forum = chat.is_forum is True
        elif hasattr(chat, "is_forum"):
            is_forum = getattr(chat, "is_forum", False) is True

        return bool(has_topics or is_forum)
    except Exception as exc:
        config.logger.warning("Failed to introspect threaded mode capabilities: %s", exc)
        return False


async def message_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message or not update.effective_chat:
        return
    msg = update.message
    if msg.forum_topic_created or msg.forum_topic_edited or msg.forum_topic_closed:
        return
    chat_id = update.effective_chat.id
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

    if is_threaded_mode(bot, update.effective_chat) and thread_id == 0:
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
    await get_intake().handle_message(msg, bot)
