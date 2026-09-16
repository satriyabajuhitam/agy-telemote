import asyncio
import logging
from typing import Optional
from pathlib import Path
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes
from telegram.constants import ParseMode

from .. import config
from .. import db
from .. import agentapi
from . import commands
from ..auth import check_auth
from ..tasks import registry as task_registry

logger = logging.getLogger("tele-gateway.topics")

async def topic_created_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handles native Telegram forum topic creation (user taps New Topic in Telegram).
    Only binds or registers thread metadata - DOES NOT create project directories.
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

    # Skip if topic was already registered (e.g. by /create, /new, or /bind)
    existing = await db.get_topic(chat_id, thread_id)
    if existing:
        logger.info("Topic %d already registered in DB, skipping native topic_created_handler", thread_id)
        return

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
            "🤖 *Antigravity Telegram*\n"
            f"• Workspace: `{raw_name}`\n"
            "• Status: 🟢 Ready\n\n"
            "Gunakan `/help` untuk melihat daftar perintah."
        )
        await context.bot.send_message(
            chat_id=chat_id,
            message_thread_id=thread_id,
            text=msg,
            parse_mode=ParseMode.MARKDOWN
        )
    else:
        # Default to No Project (unattached)
        model = config.DEFAULT_MODEL
        default_topic_name = raw_name if raw_name.lower() not in ["/start", "start", "new topic", ""] else "General"

        await db.save_topic(
            thread_id=thread_id,
            chat_id=chat_id,
            topic_name=default_topic_name,
            workspace_path="",
            conversation_id=None,
            model=model
        )

        # If user created topic with /start, let start_handler handle the single greeting
        if raw_name.lower() in ["/start", "start"]:
            return

        display_title = f"'{raw_name}'" if raw_name.lower() not in ["new topic", ""] else "Baru"
        msg = (
            "🤖 *Antigravity Telegram*\n"
            "• Workspace: No Project\n"
            "• Status: 🟢 Ready\n\n"
            "Gunakan `/help` untuk melihat daftar perintah."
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

async def topic_bind_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """
    Handles inline keyboard selection when binding an existing workspace to a thread.
    """
    query = update.callback_query
    if not query or not query.data:
        return

    await query.answer()
    user = update.effective_user
    if not user or not check_auth(update):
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


async def get_sync_chat_id() -> Optional[int]:
    """Determines the active supergroup or user DM chat_id for syncing forum topics."""
    # 1. Prefer user DM (chat_id > 0) from TELEGRAM_ALLOWED_USERS
    if config.TELEGRAM_ALLOWED_USERS:
        for uid in config.TELEGRAM_ALLOWED_USERS:
            if uid > 0:
                return uid

    async with db.get_db_connection() as conn:
        # 2. Prefer any chat with existing forum topics (thread_id > 0)
        async with conn.execute("SELECT chat_id FROM topics WHERE thread_id > 0 ORDER BY updated_at DESC LIMIT 1") as cursor:
            row = await cursor.fetchone()
            if row and row["chat_id"]:
                return int(row["chat_id"])
        # 3. Supergroup forum chats (negative chat_id)
        async with conn.execute("SELECT chat_id FROM topics WHERE chat_id < 0 ORDER BY updated_at DESC LIMIT 1") as cursor:
            row = await cursor.fetchone()
            if row and row["chat_id"]:
                return int(row["chat_id"])
        # 4. Any recorded chat in topics
        async with conn.execute("SELECT chat_id FROM topics ORDER BY updated_at DESC LIMIT 1") as cursor:
            row = await cursor.fetchone()
            if row and row["chat_id"]:
                return int(row["chat_id"])

    # Fallback to configured allowed users
    if config.TELEGRAM_ALLOWED_USERS:
        return next(iter(config.TELEGRAM_ALLOWED_USERS))
    return None


async def sync_remote_trajectories(bot) -> None:
    """
    Polls Language Server GetAllCascadeTrajectories and creates Telegram forum topics
    for new sessions initiated in Remote Control Antigravity.
    Also syncs subsequent messages, responses, and pending waiting steps (approvals/questions) into threads.
    """
    try:
        trajectories = await agentapi.get_all_cascade_trajectories()
        if not trajectories:
            return

        registered_conv_ids = await db.get_registered_conversation_ids()
        target_chat_id = await get_sync_chat_id()
        if not target_chat_id:
            logger.debug("No valid chat_id found for remote trajectory sync.")
            return

        from . import messages as msg_module

        # 1. Detect and create topics for new top-level trajectories
        for cid, summary in trajectories.items():
            if cid in registered_conv_ids:
                continue

            meta = summary.get("trajectoryMetadata", {})
            # Skip subagents / internal workers (nestingDepth > 0 or parentConversationId set)
            if meta.get("parentConversationId") or (meta.get("nestingDepth") and meta.get("nestingDepth") > 0):
                continue

            title = summary.get("summary", "").strip()
            workspaces = summary.get("workspaces", [])
            ws_uri = workspaces[0].get("workspaceFolderAbsoluteUri", "") if workspaces else ""
            ws_path = ws_uri.replace("file://", "") if ws_uri.startswith("file://") else ""

            if not title or title.startswith("<original_task"):
                ws_name = Path(ws_path).name if ws_path else ""
                title = f"{ws_name} ({cid[:6]})" if ws_name else f"Remote-{cid[:8]}"
            else:
                title = title.split("\n")[0].replace("*", "").replace("`", "").strip()
                if len(title) > 60:
                    title = title[:57] + "..."

            if not title:
                title = f"Remote-{cid[:8]}"

            try:
                topic = await bot.create_forum_topic(chat_id=target_chat_id, name=title)
                thread_id = topic.message_thread_id
                logger.info("Created synced forum topic '%s' (thread_id=%d) for cascade %s", title, thread_id, cid)
            except Exception as e:
                logger.warning("Failed to create forum topic for cascade %s: %s", cid, e)
                continue

            # Discover initial user prompt and step index
            initial_prompt = None
            initial_step_index = 0
            try:
                steps = await agentapi.get_cascade_trajectory_steps(cid)
                for s in steps:
                    info = agentapi.extract_step_content(s)
                    if info["type"] == "USER_INPUT" and info["content"]:
                        initial_prompt = info["content"]
                        initial_step_index = info["step_index"]
                        break
            except Exception as e:
                logger.debug("Failed to retrieve initial step info for cascade %s: %s", cid, e)

            await db.save_topic(
                thread_id=thread_id,
                chat_id=target_chat_id,
                topic_name=title,
                workspace_path=ws_path,
                conversation_id=cid,
                model=config.DEFAULT_MODEL,
                last_synced_step_index=initial_step_index
            )
            registered_conv_ids.add(cid)

            welcome_msg = (
                f"🖥️ *Sesi Remote Control Terdeteksi*\n"
                f"────────────────────────\n"
                f"• **Topik**: `{title}`\n"
                f"• **Conversation ID**: `{cid}`\n"
                f"• **Path**: `{ws_path or 'No Project'}`\n"
                f"• **Status**: 🟢 Tersinkronisasi\n\n"
                f"Sesi dari Remote Control Antigravity terhubung dengan thread Telegram ini. "
                f"Pesan dan persetujuan tindakan akan otomatis disinkronkan ke sini."
            )
            try:
                await bot.send_message(
                    chat_id=target_chat_id,
                    message_thread_id=thread_id,
                    text=welcome_msg,
                    parse_mode=ParseMode.MARKDOWN
                )
            except Exception as e:
                logger.error("Failed to send sync welcome message to thread %d: %s", thread_id, e)

            # Retrieve and forward the user's initial prompt from Remote Control as a separate message bubble
            try:
                if not initial_prompt:
                    await asyncio.sleep(0.8)
                    retry_steps = await agentapi.get_cascade_trajectory_steps(cid)
                    for s in retry_steps:
                        info = agentapi.extract_step_content(s)
                        if info["type"] == "USER_INPUT" and info["content"]:
                            initial_prompt = info["content"]
                            initial_step_index = info["step_index"]
                            await db.update_last_synced_step(thread_id, initial_step_index)
                            break

                if initial_prompt:
                    prompt_msg = f"💬 **Pesan Pengguna (Remote Control):**\n\n{initial_prompt}"
                    await msg_module.send_long_message(
                        bot,
                        target_chat_id,
                        thread_id,
                        prompt_msg
                    )
                    logger.info("Sent initial remote prompt to thread %d for cascade %s", thread_id, cid)
            except Exception as e:
                logger.error("Failed to send initial remote prompt to thread %d: %s", thread_id, e)

            # Check if this new conversation already needs interaction
            waiting_info = await agentapi.get_waiting_step_info(cid)
            if waiting_info:
                await msg_module.dispatch_waiting_interaction(bot, target_chat_id, thread_id, cid, waiting_info)

        # 2. Check existing synced topics:
        # a) If deleted in Remote Control -> delete Telegram forum topic and purge local DB
        # b) Step-milestone sync for subsequent user prompts & final agent responses
        # c) Check for newly appeared or resolved waiting steps (questions/approvals)
        async with db.get_db_connection() as conn:
            async with conn.execute(
                "SELECT thread_id, chat_id, conversation_id, last_synced_step_index FROM topics WHERE conversation_id IS NOT NULL AND conversation_id != '' AND thread_id > 0"
            ) as cursor:
                active_topics = await cursor.fetchall()

        for top in active_topics:
            t_id = top["thread_id"]
            c_id = top["conversation_id"]
            c_chat_id = top["chat_id"]

            # Check if this cascade was deleted in Remote Control
            if trajectories and c_id not in trajectories:
                logger.info("Cascade %s was deleted from Remote Control. Deleting Telegram forum topic %d...", c_id, t_id)
                task_registry.cancel(t_id)
                await db.delete_topic(t_id)
                try:
                    await bot.delete_forum_topic(chat_id=c_chat_id, message_thread_id=t_id)
                except Exception as e:
                    logger.warning("Failed to delete_forum_topic %d for deleted cascade %s: %s", t_id, c_id, e)
                continue

            # Check if an active waiting interaction was resolved remotely
            if t_id in msg_module.active_interactions:
                inter = msg_module.active_interactions.get(t_id)
                if inter:
                    res = await agentapi.get_step_resolution(c_id, inter.get("step_index"))
                    if res and not res.get("is_waiting"):
                        logger.info("Interaction for topic %d resolved remotely (approved=%s). Syncing to Telegram...", t_id, res.get("approved"))
                        await msg_module.resolve_interaction_remotely(bot, t_id, inter, res)

            # Step-Milestone Poller for subsequent messages (only when not actively running a local Telegram prompt)
            if not task_registry.is_active(t_id):
                try:
                    steps = await agentapi.get_cascade_trajectory_steps(c_id)
                    last_synced = top["last_synced_step_index"] if top["last_synced_step_index"] is not None else 0

                    for s in steps:
                        info = agentapi.extract_step_content(s)
                        s_idx = info["step_index"]
                        if s_idx <= last_synced:
                            continue
                        if info["status"] in ("WAITING", "RUNNING", "PENDING"):
                            # In-progress or waiting step: do not advance past it
                            break

                        if info["type"] == "USER_INPUT":
                            if info["content"]:
                                user_msg = f"💬 **Pesan Pengguna (Remote Control):**\n\n{info['content']}"
                                await msg_module.send_long_message(bot, c_chat_id, t_id, user_msg)
                                logger.info("Synced remote user message (step %d) to thread %d", s_idx, t_id)
                            last_synced = s_idx
                            await db.update_last_synced_step(t_id, s_idx)

                        elif info["type"] == "PLANNER_RESPONSE":
                            # Only sync real agent responses, NOT internal tool calls
                            if info["content"] and not info["has_tool_calls"]:
                                await msg_module.send_long_message(bot, c_chat_id, t_id, info["content"])
                                logger.info("Synced remote agent response (step %d) to thread %d", s_idx, t_id)
                            last_synced = s_idx
                            await db.update_last_synced_step(t_id, s_idx)

                        else:
                            last_synced = s_idx
                            await db.update_last_synced_step(t_id, s_idx)
                except Exception as e:
                    logger.error("Failed to sync trajectory steps for thread %d (cascade %s): %s", t_id, c_id, e)

            # Check for newly appeared waiting steps (questions/approvals)
            if t_id not in msg_module.active_interactions:
                waiting_info = await agentapi.get_waiting_step_info(c_id)
                if waiting_info:
                    await msg_module.dispatch_waiting_interaction(bot, c_chat_id, t_id, c_id, waiting_info)


    except Exception as e:
        logger.error("Error during sync_remote_trajectories: %s", e, exc_info=True)


async def start_remote_sync_poller(bot, interval_seconds: float = 7.0) -> None:
    """Background loop that periodically syncs Remote Control trajectories with Telegram."""
    logger.info("Starting remote control trajectory background sync poller (interval=%.1fs)", interval_seconds)
    while True:
        try:
            await sync_remote_trajectories(bot)
        except asyncio.CancelledError:
            logger.info("Remote sync poller cancelled.")
            break
        except Exception as e:
            logger.error("Unexpected error in remote sync poller: %s", e, exc_info=True)
        await asyncio.sleep(interval_seconds)


