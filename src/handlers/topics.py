import logging
from telegram import Update
from telegram.ext import ContextTypes
from telegram.constants import ParseMode

from .. import config
from .. import db
from ..auth import check_auth
from ..tasks import registry as task_registry

logger = logging.getLogger("agy-telemote.topics")


async def topic_created_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handles native Telegram forum topic creation (user taps New Topic in Telegram).
    Always binds thread metadata to config.PROJECT_DIR.
    """
    if not update.message or not update.message.forum_topic_created:
        return

    user = update.effective_user
    if not user or not check_auth(update):
        return

    chat_id = update.effective_chat.id
    thread_id = update.message.message_thread_id
    raw_name = update.message.forum_topic_created.name.strip()

    logger.info("Native forum topic created in chat %d, thread %d: '%s'", chat_id, thread_id, raw_name)

    # Skip if topic was already registered (e.g. by /new)
    existing = await db.get_topic(chat_id, thread_id)
    if existing:
        logger.info("Topic %d already registered in DB, skipping native topic_created_handler", thread_id)
        return

    model = config.DEFAULT_MODEL
    topic_name = raw_name if raw_name.lower() not in ["/start", "start", "new topic", ""] else f"{config.PROJECT_DIR.name} (Sesi Baru)"

    await db.save_topic(
        thread_id=thread_id,
        chat_id=chat_id,
        topic_name=topic_name,
        workspace_path=str(config.PROJECT_DIR),
        conversation_id=None,
        model=model,
        last_synced_step_index=0
    )

    # If user created topic with /start, let start_handler handle the single greeting
    if raw_name.lower() in ["/start", "start"]:
        return

    safe_title = topic_name.replace("`", "")
    safe_ws = config.PROJECT_DIR.name.replace("`", "")
    safe_path = str(config.PROJECT_DIR).replace("`", "")
    msg = (
        f"🤖 *Antigravity Telemote* (`{safe_title}`)\n"
        f"• Workspace: `{safe_ws}`\n"
        f"• Path: `{safe_path}`\n"
        f"• Model: `{model}`\n"
        "• Status: 🟢 Ready\n\n"
        "Ada yang mau kita kerjakan bareng? Langsung ketik instruksi atau kirim Voice Note ya! Ketik `/help` untuk panduan."
    )
    try:
        await context.bot.send_message(
            chat_id=chat_id,
            message_thread_id=thread_id,
            text=msg,
            parse_mode=ParseMode.MARKDOWN
        )
    except Exception:
        await context.bot.send_message(
            chat_id=chat_id,
            message_thread_id=thread_id,
            text=msg.replace("*", "").replace("`", "")
        )


async def topic_edited_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handles native Telegram forum topic rename.
    Only updates topic_name in SQLite database. Does NOT rename or modify project files.
    """
    if not update.message or not update.message.forum_topic_edited:
        return

    user = update.effective_user
    if not user or not check_auth(update):
        return

    chat_id = update.effective_chat.id
    thread_id = update.message.message_thread_id
    new_name = update.message.forum_topic_edited.name

    if not new_name or not thread_id:
        return

    new_name = new_name.strip()
    logger.info("Native forum topic rename event in chat %d, thread %d -> '%s'", chat_id, thread_id, new_name)

    topic = await db.get_topic(chat_id, thread_id)
    if topic:
        old_name = topic.get("topic_name")
        await db.update_topic_name(thread_id, new_name)
        logger.info("Database sync: thread %d topic_name updated from '%s' to '%s'", thread_id, old_name, new_name)
    else:
        await db.save_topic(
            thread_id=thread_id,
            chat_id=chat_id,
            topic_name=new_name,
            workspace_path=str(config.PROJECT_DIR),
            conversation_id=None,
            model=config.DEFAULT_MODEL,
            last_synced_step_index=0
        )
        logger.info("Database sync: new thread %d registered on rename event -> '%s'", thread_id, new_name)


async def topic_closed_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handles native Telegram forum topic close event.
    Cancels any active agent tasks running in this thread.
    """
    if not update.message or not update.message.forum_topic_closed:
        return

    thread_id = update.message.message_thread_id
    if thread_id:
        cancelled = task_registry.cancel(thread_id)
        if cancelled:
            logger.info("Topic %d closed by user. Active agent task cancelled.", thread_id)
