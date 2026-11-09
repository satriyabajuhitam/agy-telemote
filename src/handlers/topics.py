import logging
from telegram import ForceReply, Update
from telegram.error import NetworkError, TelegramError, TimedOut
from telegram.ext import ContextTypes

from .. import config
from .. import db
from ..auth import check_auth
from ..intake import PendingActionTracker, PENDING_TITLE_RENAME
from ..presentation import deliver_text, sync_topic_title, truncate_topic_title
from ..tasks import topic_queue

logger = logging.getLogger("agy-telemote.topics")

BOT_COMMAND_ALIASES: frozenset[str] = frozenset(
    {
        "start",
        "help",
        "create",
        "new",
        "model",
        "bind",
        "stop",
        "clear",
        "delete",
        "list",
        "status",
        "plan",
        "boost",
        "goal",
        "grill_me",
        "grill-me",
        "teamwork",
        "teamwork-preview",
        "learn",
        "title",
        "tittle",
        "rename",
        "effort",
        "quota",
        "switch",
    }
)


def is_bot_command_name(name: str) -> bool:
    stripped = name.strip()
    if not stripped:
        return False
    if stripped.startswith("/"):
        return True
    return stripped.lower() in BOT_COMMAND_ALIASES


async def topic_created_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handles native Telegram forum topic creation (user taps New Topic in Telegram).
    Always binds thread metadata to config.PROJECT_DIR.
    """
    if not update.message or not update.message.forum_topic_created or not update.effective_chat:
        return

    user = update.effective_user
    if not user or not check_auth(update):
        return

    chat_id = update.effective_chat.id
    raw_thread_id = (
        update.message.message_thread_id
        if update.message.message_thread_id is not None
        else update.message.message_id
    )
    if type(raw_thread_id) is not int or raw_thread_id <= 0:
        return
    thread_id = raw_thread_id
    created = update.message.forum_topic_created
    raw_name = truncate_topic_title((created.name or "").strip()) if created else ""

    logger.info(
        "Native forum topic created in chat %d, thread %d: '%s'", chat_id, thread_id, raw_name
    )

    # [EDGE-GREET-03] / [RECON-01] Opportunistic placeholder reconciliation or duplicate greeting suppression
    try:
        existing = await db.get_topic(chat_id, thread_id)
    except Exception as e:
        logger.error(
            "Failed to retrieve existing topic for chat %d, thread %d during reconciliation: %s",
            chat_id,
            thread_id,
            e,
        )
        return

    if existing:
        existing_name = existing.get("topic_name")
        if existing_name in [f"Topic-{thread_id}", "General"]:
            clean_raw_name = " ".join(raw_name.split()).lower()
            is_authentic = (
                bool(clean_raw_name)
                and not is_bot_command_name(raw_name)
                and clean_raw_name not in ["new topic", "topik baru"]
            )
            if is_authentic:
                try:
                    await db.update_topic_name(chat_id, thread_id, raw_name)
                    logger.info(
                        "Reconciled placeholder topic %d in chat %d ('%s' -> '%s')",
                        thread_id,
                        chat_id,
                        existing_name,
                        raw_name,
                    )
                except Exception as e:
                    logger.error(
                        "Failed to reconcile placeholder topic name for chat %d, thread %d: %s",
                        chat_id,
                        thread_id,
                        e,
                    )
            else:
                logger.info(
                    "Topic %d in chat %d has placeholder '%s' but raw_name '%s' is not authentic; skipping reconciliation",
                    thread_id,
                    chat_id,
                    existing_name,
                    raw_name,
                )
        else:
            logger.info(
                "Topic %d in chat %d already registered with authentic title in DB, skipping native topic_created_handler",
                thread_id,
                chat_id,
            )
        return

    model = config.DEFAULT_MODEL
    default_name = truncate_topic_title(f"{config.PROJECT_DIR.name} (New Session)")
    clean_name = " ".join(raw_name.split()).lower()
    is_default_desktop_name = (not clean_name) or (clean_name in ["new topic", "topik baru"])
    topic_name = (
        default_name
        if is_default_desktop_name or raw_name.lower() in ["/start", "start"]
        else raw_name
    )

    try:
        await db.save_topic(
            chat_id=chat_id,
            thread_id=thread_id,
            topic_name=topic_name,
            workspace_path=str(config.PROJECT_DIR),
            conversation_id=None,
            model=model,
            last_synced_step_index=0,
        )
    except Exception as e:
        logger.error(
            "Failed to save topic in chat %d, thread %d: %s",
            chat_id,
            thread_id,
            e,
        )
        return

    if is_bot_command_name(raw_name):
        return

    reply_markup = None
    if is_default_desktop_name:
        try:
            sync_res = await sync_topic_title(chat_id, thread_id, default_name, context.bot)
            if not sync_res.success:
                logger.warning(
                    "Proactive desktop topic rename failed for chat %d, thread %d: %s",
                    chat_id,
                    thread_id,
                    sync_res.message,
                )
        except Exception as e:
            logger.warning(
                "Proactive desktop topic rename failed for chat %d, thread %d: %s",
                chat_id,
                thread_id,
                e,
            )
        PendingActionTracker.set_pending(chat_id, thread_id, PENDING_TITLE_RENAME)
        reply_markup = ForceReply(selective=True)

    safe_title = topic_name.replace("`", "")
    safe_project = config.PROJECT_DIR.name.replace("`", "")
    safe_path = str(config.PROJECT_DIR).replace("`", "")
    msg = (
        f"🤖 *Antigravity Telemote* (`{safe_title}`)\n"
        f"• Target Project: `{safe_project}`\n"
        f"• Path: `{safe_path}`\n"
        f"• Model: `{model}`\n"
        "• Status: 🟢 Ready\n\n"
    )
    if is_default_desktop_name:
        msg += "🏷️ Topik baru terdeteksi dengan judul default. Balas pesan ini untuk memberikan judul khusus untuk sesi topik ini."

    try:
        await deliver_text(context.bot, chat_id, thread_id, msg, reply_markup=reply_markup)
    except (NetworkError, TimedOut, TelegramError) as e:
        logger.warning(
            "Failed to deliver welcome message in chat %d, thread %d: %s", chat_id, thread_id, e
        )


async def topic_edited_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handles native Telegram forum topic rename.
    Only updates topic_name in SQLite database. Does NOT rename or modify project files.
    """
    if not update.message or not update.message.forum_topic_edited or not update.effective_chat:
        return

    user = update.effective_user
    if not user or not check_auth(update):
        return

    chat_id = update.effective_chat.id
    thread_id = update.message.message_thread_id
    edited = update.message.forum_topic_edited
    new_name = truncate_topic_title((edited.name or "").strip()) if edited else ""

    if not new_name or not thread_id:
        return

    logger.info(
        "Native forum topic rename event in chat %d, thread %d -> '%s'",
        chat_id,
        thread_id,
        new_name,
    )

    topic = await db.get_topic(chat_id, thread_id)
    if topic:
        old_name = topic.get("topic_name")
        await db.update_topic_name(chat_id, thread_id, new_name)
        logger.info(
            "Database sync: chat %d, thread %d topic_name updated from '%s' to '%s'",
            chat_id,
            thread_id,
            old_name,
            new_name,
        )
    else:
        await db.save_topic(
            chat_id=chat_id,
            thread_id=thread_id,
            topic_name=new_name,
            workspace_path=str(config.PROJECT_DIR),
            conversation_id=None,
            model=config.DEFAULT_MODEL,
            last_synced_step_index=0,
        )
        logger.info(
            "Database sync: new thread %d in chat %d registered on rename event -> '%s'",
            thread_id,
            chat_id,
            new_name,
        )


async def topic_closed_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handles native Telegram forum topic close event.
    Cancels active Turn and drains queued turns in this thread.
    """
    if not update.message or not update.message.forum_topic_closed:
        return

    user = update.effective_user
    if not user or not check_auth(update):
        return

    chat_id = update.effective_chat.id if update.effective_chat else 0
    thread_id = update.message.message_thread_id
    if thread_id:
        drained = await topic_queue.drain(thread_id, chat_id=chat_id)
        logger.info(
            "Topic %d in chat %d closed by user. Active Turn cancelled and %d queued turns drained.",
            thread_id,
            chat_id,
            drained,
        )
