import asyncio
import logging
from pathlib import Path
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes
from telegram.constants import ParseMode

from .. import config
from .. import db
from .. import agentapi
from . import commands

logger = logging.getLogger("tele-gateway.topics")

async def topic_created_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handles native Telegram forum topic creation (user taps New Topic in Telegram).
    Only binds or registers thread metadata - DOES NOT create project directories.
    """
    if not update.message or not update.message.forum_topic_created:
        return

    user = update.effective_user
    if not user or not config.is_user_allowed(user.id):
        return

    chat_id = update.effective_chat.id
    thread_id = update.message.message_thread_id
    raw_name = update.message.forum_topic_created.name.strip()

    logger.info("Native forum topic created in chat %d, thread %d: '%s'", chat_id, thread_id, raw_name)

    # 1. Check if an existing workspace matches this name
    target_path = commands.resolve_workspace_path(raw_name)

    if target_path and target_path != config.SCRATCH_WORKSPACE:
        model = config.DEFAULT_MODEL
        await db.save_topic(
            thread_id=thread_id,
            chat_id=chat_id,
            topic_name=raw_name,
            workspace_path=str(target_path),
            conversation_id=None,
            model=model
        )
        msg = (
            f"👋 *Thread '{raw_name}' Siap!*\n"
            "────────────────────────\n"
            f"Terhubung ke workspace: `{target_path}`\n\n"
            "Silakan langsung ketik instruksi atau kirim Voice Note untuk mulai coding.\n\n"
            "💡 Ketik `/help` untuk panduan fitur & perintah."
        )
        await context.bot.send_message(
            chat_id=chat_id,
            message_thread_id=thread_id,
            text=msg,
            parse_mode=ParseMode.MARKDOWN
        )
    else:
        # Default to Scratch workspace (No Project)
        model = config.DEFAULT_MODEL
        default_topic_name = raw_name if raw_name.lower() not in ["/start", "start", "new topic", ""] else "Scratch"

        await db.save_topic(
            thread_id=thread_id,
            chat_id=chat_id,
            topic_name=default_topic_name,
            workspace_path=str(config.SCRATCH_WORKSPACE),
            conversation_id=None,
            model=model
        )

        # If user created topic with /start, let start_handler handle the single greeting
        if raw_name.lower() in ["/start", "start"]:
            return

        display_title = f"'{raw_name}'" if raw_name.lower() not in ["new topic", ""] else "Baru"
        msg = (
            f"👋 *Thread {display_title} Siap!*\n"
            "────────────────────────\n"
            "Berjalan di mode *No Project (Scratch)*.\n\n"
            "Silakan langsung ketik instruksi atau kirim Voice Note untuk mulai coding.\n\n"
            "💡 Ketik `/help` untuk panduan fitur & perintah."
        )
        await context.bot.send_message(
            chat_id=chat_id,
            message_thread_id=thread_id,
            text=msg,
            parse_mode=ParseMode.MARKDOWN
        )

async def topic_edited_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handles native Telegram forum topic rename.
    Only updates topic_name in SQLite database. Does NOT rename or modify project files.
    """
    if not update.message or not update.message.forum_topic_edited:
        return

    user = update.effective_user
    if not user or not config.is_user_allowed(user.id):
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

async def topic_closed_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handles native Telegram forum topic close event.
    Cancels any active agent tasks running in this thread.
    """
    if not update.message or not update.message.forum_topic_closed:
        return

    thread_id = update.message.message_thread_id
    if thread_id:
        cancelled = agentapi.cancel_active_task(thread_id)
        if cancelled:
            logger.info("Topic %d closed by user. Active agent task cancelled.", thread_id)

async def topic_bind_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handles inline keyboard selection when binding an existing workspace to a thread.
    """
    query = update.callback_query
    if not query or not query.data:
        return

    await query.answer()
    user = update.effective_user
    if not user or not config.is_user_allowed(user.id):
        return

    ws_name = query.data.split(":", 1)[1]
    target_path = commands.resolve_workspace_path(ws_name)
    if not target_path:
        await query.edit_message_text(f"❌ Workspace `{ws_name}` tidak ditemukan di `{config.DEFAULT_WORKSPACE_ROOT}`.")
        return

    chat_id = update.effective_chat.id
    thread_id = query.message.message_thread_id or 0
    topic = await db.get_topic(chat_id, thread_id)
    topic_name = topic["topic_name"] if topic else ws_name
    model = topic.get("model", config.DEFAULT_MODEL) if topic else config.DEFAULT_MODEL

    if ws_name.lower() == "scratch":
        topic_name = "Scratch"
        if thread_id > 0 and topic_name.lower() in ["/start", "start", "new topic", ""]:
            try:
                await context.bot.edit_forum_topic(chat_id=chat_id, message_thread_id=thread_id, name="Scratch")
            except Exception:
                pass

        await db.save_topic(
            thread_id=thread_id,
            chat_id=chat_id,
            topic_name=topic_name,
            workspace_path=str(target_path),
            conversation_id=None,
            model=model
        )

        await query.edit_message_text(
            f"📝 *Mode No Project (Scratch) Aktif!*\n\n"
            f"• **Workspace**: `{target_path}`\n"
            f"• **Model**: `{model}`\n\n"
            f"Thread ini berjalan bebas di scratch. Silakan langsung ketik instruksi atau kirim Voice Note.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # If the thread was given a temporary/placeholder name (like /start), rename it to workspace name in Telegram
    if topic_name.lower() in ["/start", "start", "new topic", ""] or not topic:
        topic_name = ws_name
        try:
            await context.bot.edit_forum_topic(chat_id=chat_id, message_thread_id=thread_id, name=ws_name)
        except Exception as e:
            logger.debug("Could not rename placeholder forum topic: %s", e)

    await db.save_topic(
        thread_id=thread_id,
        chat_id=chat_id,
        topic_name=topic_name,
        workspace_path=str(target_path),
        conversation_id=None,
        model=model
    )

    await query.edit_message_text(
        f"🔗 *Thread Terhubung ke Project!*\n\n"
        f"• **Workspace**: `{target_path}`\n"
        f"• **Model**: `{model}`\n\n"
        f"Silakan ketik instruksi atau kirim Voice Note untuk mulai coding di project ini.",
        parse_mode=ParseMode.MARKDOWN
    )

