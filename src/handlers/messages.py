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

    try:
        has_topics_enabled = getattr(bot, "has_topics_enabled", False) is True
    except Exception:
        has_topics_enabled = False
    try:
        is_forum = getattr(update.effective_chat, "is_forum", False) is True
    except Exception:
        is_forum = False

    if (has_topics_enabled or is_forum) and thread_id == 0:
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
