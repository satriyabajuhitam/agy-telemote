import asyncio
import logging
from pathlib import Path
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest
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

    if target_path:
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
            f"👋 *Thread '{raw_name}' Siap!*\n\n"
            f"🔗 Otomatis terhubung ke workspace:\n"
            f"• **Path**: `{target_path}`\n"
            f"• **Model**: `{model}`\n\n"
            f"Ketik pesan atau kirim Voice Note di sini untuk mulai coding."
        )
        await context.bot.send_message(
            chat_id=chat_id,
            message_thread_id=thread_id,
            text=msg,
            parse_mode=ParseMode.MARKDOWN
        )
    else:
        # No matching workspace folder. Do NOT create any folder on VPS.
        # Find existing workspaces in DEFAULT_WORKSPACE_ROOT to offer quick bind
        available_workspaces = []
        if config.DEFAULT_WORKSPACE_ROOT.is_dir():
            for entry in sorted(config.DEFAULT_WORKSPACE_ROOT.iterdir()):
                if entry.is_dir() and not entry.name.startswith("."):
                    available_workspaces.append(entry.name)

        keyboard = []
        row = []
        for ws in available_workspaces:
            row.append(InlineKeyboardButton(f"📁 {ws}", callback_data=f"bind_thread_ws:{ws}"))
            if len(row) == 2:
                keyboard.append(row)
                row = []
        if row:
            keyboard.append(row)

        reply_markup = InlineKeyboardMarkup(keyboard) if keyboard else None

        msg = (
            f"👋 *Thread '{raw_name}' Terbuka!*\n\n"
            f"Thread ini belum terhubung ke workspace. "
            f"Pilih salah satu workspace yang ada di bawah ini, atau gunakan perintah `/bind <nama_folder>`.\n\n"
            f"_(Catatan: Untuk membuat project folder baru di VPS, gunakan `/new <nama>`.)_"
        )
        await context.bot.send_message(
            chat_id=chat_id,
            message_thread_id=thread_id,
            text=msg,
            reply_markup=reply_markup,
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

    await db.save_topic(
        thread_id=thread_id,
        chat_id=chat_id,
        topic_name=topic_name,
        workspace_path=str(target_path),
        conversation_id=None,
        model=model
    )

    await query.edit_message_text(
        f"🔗 *Thread Terhubung!*\n\n"
        f"• **Workspace**: `{target_path}`\n"
        f"• **Model**: `{model}`\n\n"
        f"Silakan ketik instruksi atau kirim Voice Note untuk mulai coding di thread ini.",
        parse_mode=ParseMode.MARKDOWN
    )

async def periodic_prune_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Periodically checks if any registered topic has been deleted in Telegram.
    If deleted, auto-prunes from DB and deletes the session in Remote-Antigravity.
    """
    for allowed_chat_id in config.TELEGRAM_ALLOWED_USERS:
        try:
            topics = await db.list_topics(allowed_chat_id)
            if not topics:
                continue

            async def _check_and_prune(t):
                tid = t["thread_id"]
                if tid == 0:
                    return
                try:
                    await context.bot.edit_forum_topic(chat_id=allowed_chat_id, message_thread_id=tid, name=t["topic_name"])
                except BadRequest as e:
                    err_str = str(e).lower()
                    if "topic_id_invalid" in err_str or "not found" in err_str:
                        conv_id = t.get("conversation_id")
                        if conv_id:
                            await agentapi.delete_conversation(conv_id)
                        await db.delete_topic(tid)
                        logger.info("Auto-pruned dead topic %d (%s) and removed Antigravity session %s", tid, t["topic_name"], conv_id)
                except Exception:
                    pass

            await asyncio.gather(*(_check_and_prune(t) for t in topics))
        except Exception as e:
            logger.debug("Error in periodic_prune_job: %s", e)

