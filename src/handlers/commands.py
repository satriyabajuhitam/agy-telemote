import psutil
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes
from telegram.constants import ParseMode
from telegram import error as tg_error
from telegram.error import (
    Forbidden,
    NetworkError,
    RetryAfter,
    TimedOut,
)

from .. import config
from .. import db
from .. import agentapi
from .. import projects
from .. import stt
from ..auth import check_auth
from ..identity import parse_agent_profile
from ..presentation import deliver_text, safe_reply
from ..tasks import registry as task_registry
from .topics import truncate_topic_title


async def start_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    profile = parse_agent_profile(config.PROJECT_DIR)
    safe_agent_name = profile.name.replace("`", "").replace("*", "")
    safe_archetype = (
        f" ({profile.archetype.replace('`', '').replace('*', '')})"
        if profile.archetype
        else ""
    )

    safe_ws_name = config.PROJECT_DIR.name.replace("`", "")
    safe_ws_path = str(config.PROJECT_DIR).replace("`", "")

    msg = (
        f"👋 *Hello! I am {safe_agent_name}{safe_archetype}, your Antigravity assistant.*\n"
        "────────────────────────\n"
        "Currently connected directly to Target Project:\n"
        f"📁 `{safe_ws_name}` (`{safe_ws_path}`)\n\n"
        "You can send coding instructions, upload files/photos, or send voice notes.\n\n"
        "💡 Need command help? Type `/help`!"
    )
    await safe_reply(update.message, msg)


async def help_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    safe_ws_name = config.PROJECT_DIR.name.replace("`", "")
    safe_ws_path = str(config.PROJECT_DIR).replace("`", "")

    msg = (
        "📖 *Assistant Usage Guide (Single-Project)*\n"
        "────────────────────────\n"
        f"All Sessions here operate directly on the Single-Project Target Project `{safe_ws_name}` (`{safe_ws_path}`).\n\n"
        "🎯 *Key Commands:*\n"
        "• `/new [title]` — Start a new topic/session for a separate task\n"
        "• `/status` — View VPS resources, Gateway health, & active session\n"
        "• `/model` — Switch AI model (Flash Lite / Flash / Pro)\n"
        "• `/clear` — Reset active Session trajectory in this topic (fresh start)\n"
        "• `/stop` — Cancel active task or clear queue\n"
        "• `/delete` — Delete this topic and permanently purge session memory\n\n"
        "🎙️ *Practical Tips:*\n"
        "• Send voice notes for hands-free prompt transcription!\n"
        "• Upload images/documents directly into the project's `uploads/`."
    )
    await safe_reply(update.message, msg)


async def create_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    safe_ws_name = config.PROJECT_DIR.name.replace("`", "")
    safe_ws_path = str(config.PROJECT_DIR).replace("`", "")

    msg = (
        "ℹ️ *Single-Project Mode Active*\n"
        "────────────────────────\n"
        "Locked to Target Project:\n"
        f"📁 `{safe_ws_name}` (`{safe_ws_path}`)\n\n"
        "You do not need to `/create` Target Projects anymore. Simply use `/new [title]` to create a new session topic!"
    )
    await safe_reply(update.message, msg)


async def new_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id
    origin_thread = update.message.message_thread_id or 0

    current_topic = await db.get_topic(chat_id, origin_thread)
    model = (
        current_topic.get("model", config.DEFAULT_MODEL) if current_topic else config.DEFAULT_MODEL
    )

    args = context.args or []
    custom_title = " ".join(args).strip() if args else ""
    raw_title = custom_title if custom_title else f"{config.PROJECT_DIR.name} (New Session)"
    clean_title = " ".join(raw_title.replace("\n", " ").split()).strip()
    default_name = truncate_topic_title(
        " ".join(f"{config.PROJECT_DIR.name} (New Session)".replace("\n", " ").split())
    )
    topic_name = (truncate_topic_title(clean_title).strip() if clean_title else "") or default_name
    target_workspace = str(config.PROJECT_DIR)

    created_topic = False
    thread_id = origin_thread

    try:
        topic = await context.bot.create_forum_topic(chat_id=chat_id, name=topic_name)
        thread_id = topic.message_thread_id
        created_topic = True
    except RetryAfter as e:
        config.logger.warning(
            "Rate-limited creating forum topic in chat %d: retry in %ss", chat_id, e.retry_after
        )
        raw_s = getattr(e, "retry_after", 1)
        try:
            s = max(1, int(float(raw_s)))
        except (ValueError, TypeError):
            s = 1
        await safe_reply(update.message, f"⏳ Telegram rate limit reached. Please retry in {s}s.")
        return
    except tg_error.BadRequest as e:
        err_msg = str(e).lower()
        clean_err = err_msg.replace("_", " ")
        if any(
            keyword in clean_err
            for keyword in (
                "topic title",
                "topic name",
                "name is empty",
                "name empty",
                "title is empty",
                "title empty",
                "name is too long",
                "name too long",
                "title is too long",
                "title too long",
                "name is invalid",
                "name invalid",
                "title is invalid",
                "title invalid",
                "invalid topic",
            )
        ) or any(
            keyword in err_msg
            for keyword in (
                "topic_title",
                "topic_name",
                "name_invalid",
                "title_invalid",
                "name_empty",
                "title_empty",
                "name_too_long",
                "title_too_long",
            )
        ):
            config.logger.warning("Invalid forum topic title in chat %d: %s", chat_id, e)
            await safe_reply(
                update.message,
                "⚠️ Invalid topic title. Active Session preserved; please retry with a valid title.",
            )
            return
        config.logger.info(
            "Terminal failure creating forum topic in chat %d (falling back to flat DM): %s",
            chat_id,
            e,
        )
        thread_id = origin_thread
        created_topic = False
    except Forbidden as e:
        config.logger.info(
            "Terminal failure creating forum topic in chat %d (falling back to flat DM): %s",
            chat_id,
            e,
        )
        thread_id = origin_thread
        created_topic = False
    except (TimedOut, NetworkError) as e:
        config.logger.warning("Network failure creating forum topic in chat %d: %s", chat_id, e)
        await safe_reply(
            update.message,
            "⚠️ Network timeout communicating with Telegram. Active session preserved; please retry.",
        )
        return
    except Exception as e:
        config.logger.error(
            "Unexpected error creating forum topic in chat %d: %s", chat_id, e, exc_info=True
        )
        thread_id = origin_thread
        created_topic = False

    if not created_topic:
        await task_registry.drain(origin_thread, chat_id=chat_id)

        if current_topic:
            old_conv_id = current_topic.get("conversation_id")
            if old_conv_id:
                try:
                    await agentapi.delete_conversation(old_conv_id)
                except Exception as e:
                    config.logger.warning(
                        "Failed to delete old conversation %s on flat reset: %s", old_conv_id, e
                    )

    # Save new session topic (lazy conversation initialization)
    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id,
        topic_name=topic_name,
        workspace_path=target_workspace,
        conversation_id=None,
        model=model,
        last_synced_step_index=0,
    )

    safe_topic_name = topic_name.replace("`", "")
    safe_ws_name = config.PROJECT_DIR.name.replace("`", "")
    safe_workspace = target_workspace.replace("`", "")

    if created_topic:
        welcome_msg = (
            f"🚀 *New Session Ready:* `{safe_topic_name}`\n"
            "────────────────────────\n"
            f"• Target Project: `{safe_ws_name}`\n"
            f"• Path: `{safe_workspace}`\n"
            f"• AI Model: `{model}`\n"
            f"• Topic ID: `{thread_id}`\n\n"
        )
        confirm_msg = (
            f"✅ New session `{safe_topic_name}` created in the adjacent tab for Target Project `{safe_ws_name}`!\n"
            "Please open the topic to proceed."
        )

        await deliver_text(context.bot, chat_id, thread_id, welcome_msg)

        if origin_thread != thread_id:
            await safe_reply(update.message, confirm_msg)
    else:
        status_msg = (
            f"✅ New session for Target Project `{safe_ws_name}` active in this thread!\n"
            f"• Model: `{model}`\n\n"
            "Send text instructions or voice notes to start coding!"
        )
        if chat_id > 0:
            status_msg += (
                "\n\n💡 Tip: To enable dedicated topic tabs in 1-on-1 private chat, "
                "open @BotFather → Mini App → Bot Settings → enable Threaded Mode."
            )
        await safe_reply(update.message, status_msg)


async def bind_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    safe_ws_name = config.PROJECT_DIR.name.replace("`", "")
    safe_ws_path = str(config.PROJECT_DIR).replace("`", "")

    msg = (
        "ℹ️ *Single-Project Mode Active*\n"
        "────────────────────────\n"
        "All sessions are automatically bound to Target Project:\n"
        f"📁 `{safe_ws_name}` (`{safe_ws_path}`)\n\n"
        "`/bind` is disabled. Use `/new [title]` to start a new session topic!"
    )
    await safe_reply(update.message, msg)


async def model_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id
    thread_id = update.message.message_thread_id or 0

    topic = await db.get_topic(chat_id, thread_id)
    current_model = topic["model"] if topic else config.DEFAULT_MODEL

    args = context.args or []
    if args:
        target_model = args[0].strip().lower()
        if target_model not in config.ALLOWED_MODELS:
            await safe_reply(
                update.message,
                f"⚠️ Model `{target_model}` tidak valid. Pilihan: `flash_lite`, `flash`, `pro`.",
            )
            return

        if not topic:
            default_name = "General" if thread_id == 0 else f"Topic {thread_id}"
            await db.save_topic(
                chat_id=chat_id,
                thread_id=thread_id,
                topic_name=default_name,
                workspace_path=str(config.PROJECT_DIR),
                conversation_id=None,
                model=target_model,
                last_synced_step_index=0,
            )
        else:
            await db.update_topic_model(chat_id, thread_id, target_model)
        await safe_reply(
            update.message,
            f"✅ Model untuk topic ini diubah ke: `{target_model}`",
        )
        return

    # Tampilkan inline buttons
    keyboard = [
        [
            InlineKeyboardButton("⚡ Flash Lite (Cepat)", callback_data="model_select:flash_lite"),
            InlineKeyboardButton("🚀 Flash (Seimbang)", callback_data="model_select:flash"),
            InlineKeyboardButton("🧠 Pro (Mendalam)", callback_data="model_select:pro"),
        ]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    await safe_reply(
        update.message,
        f"⚙️ *Pengaturan Model AI*\n\n"
        f"Saat ini kita pakai model: `{current_model}`\n"
        "Pilih model yang mau digunakan untuk topik ini:",
        reply_markup=reply_markup,
    )


async def model_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return

    await query.answer()
    if not check_auth(update):
        return

    data = query.data
    if data.startswith("model_select:"):
        selected_model = data.split(":", 1)[1]
        chat_id = update.effective_chat.id
        thread_id = query.message.message_thread_id or 0

        topic = await db.get_topic(chat_id, thread_id)
        if not topic:
            default_name = "General" if thread_id == 0 else f"Topic {thread_id}"
            await db.save_topic(
                chat_id=chat_id,
                thread_id=thread_id,
                topic_name=default_name,
                workspace_path=str(config.PROJECT_DIR),
                conversation_id=None,
                model=selected_model,
                last_synced_step_index=0,
            )
        else:
            await db.update_topic_model(chat_id, thread_id, selected_model)

        await query.edit_message_text(
            f"✅ Mantap! Model untuk topik ini diubah ke: `{selected_model}`",
            parse_mode=ParseMode.MARKDOWN,
        )


async def stop_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id
    thread_id = update.message.message_thread_id or 0
    was_active = task_registry.is_active(thread_id, chat_id=chat_id)
    drained = await task_registry.drain(thread_id, chat_id=chat_id)

    if was_active and drained > 0:
        await safe_reply(
            update.message,
            f"🛑 Active task and {drained} queued task(s) cancelled!",
        )
    elif drained > 0:
        await safe_reply(
            update.message,
            f"🛑 {drained} queued task(s) cancelled.",
        )
    elif was_active:
        await safe_reply(
            update.message,
            "🛑 Active task stopped!",
        )
    else:
        await safe_reply(
            update.message,
            "ℹ️ No active task is currently running.",
        )


async def clear_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id
    thread_id = update.message.message_thread_id or 0

    await task_registry.drain(thread_id, chat_id=chat_id)

    topic = await db.get_topic(chat_id, thread_id)
    if not topic:
        default_name = "General" if thread_id == 0 else f"Topic {thread_id}"
        await db.save_topic(
            chat_id=chat_id,
            thread_id=thread_id,
            topic_name=default_name,
            workspace_path=str(config.PROJECT_DIR),
            conversation_id=None,
            model=config.DEFAULT_MODEL,
        )
        topic = await db.get_topic(chat_id, thread_id)

    old_conv_id = topic.get("conversation_id") if topic else None
    if old_conv_id:
        try:
            await agentapi.delete_conversation(old_conv_id)
        except Exception as e:
            config.logger.warning("Failed to delete old conversation %s: %s", old_conv_id, e)

    await db.update_last_synced_step(chat_id, thread_id, 0)
    await db.update_conversation_id(chat_id, thread_id, None)
    await safe_reply(
        update.message,
        "🧹 Cleared! Active Session trajectory in this topic has been reset. Ready for a fresh Session!",
    )


async def delete_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id
    thread_id = update.message.message_thread_id or 0

    if thread_id == 0:
        if chat_id > 0:
            await safe_reply(
                update.message,
                "⚠️ Flat DM session cannot be deleted. Use /clear to reset active Session trajectory, or enable Threaded Mode in @BotFather to use deletable topic tabs.",
            )
        else:
            await safe_reply(
                update.message,
                "⚠️ The General thread cannot be deleted. Use `/delete` inside the specific topic you want to remove.",
            )
        return

    topic = await db.get_topic(chat_id, thread_id)
    topic_name = topic["topic_name"] if topic else f"Topic {thread_id}"
    conv_id = topic.get("conversation_id") if topic else None

    # Stop active agent task if any and drain pending turns
    await task_registry.drain(thread_id, chat_id=chat_id)

    # Delete conversation from disk if present
    if conv_id:
        try:
            await agentapi.delete_conversation(conv_id)
        except Exception as e:
            config.logger.warning("Failed to delete conversation %s: %s", conv_id, e)

    # Delete topic from database
    await db.delete_topic(chat_id, thread_id)

    # Delete forum topic from Telegram DM
    try:
        await context.bot.delete_forum_topic(chat_id=chat_id, message_thread_id=thread_id)
    except Exception as e:
        config.logger.warning("Failed to delete_forum_topic %d on Telegram: %s", thread_id, e)

    # Inform user in General
    safe_topic_name = topic_name.replace("`", "")
    del_msg = f"🗑️ Topic `{safe_topic_name}` (ID: `{thread_id}`) and its active Session trajectory have been permanently deleted."
    await deliver_text(context.bot, chat_id, 0, del_msg)


async def list_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    safe_ws_name = config.PROJECT_DIR.name.replace("`", "")

    msg = (
        "ℹ️ *Single-Project Mode Active*\n"
        "────────────────────────\n"
        f"All interactions are centered on Target Project `{safe_ws_name}`.\n\n"
        "Type `/status` to view active session summary and Gateway health!"
    )
    await safe_reply(update.message, msg)


async def status_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id
    thread_id = update.message.message_thread_id or 0

    ws_name = config.PROJECT_DIR.name.replace("`", "")
    ws_path = str(config.PROJECT_DIR).replace("`", "")
    try:
        project_id = str(projects.get_or_create_project_id(config.PROJECT_DIR)).replace("`", "")
    except Exception as e:
        config.logger.warning("Could not obtain project ID for status: %s", e)
        project_id = "unknown"

    topic = await db.get_topic(chat_id, thread_id) if thread_id >= 0 else None
    raw_topic_name = (
        topic.get("topic_name", "General")
        if topic
        else ("General" if thread_id == 0 else f"Topic {thread_id}")
    )
    topic_name = raw_topic_name.replace("`", "")
    topic_model = topic.get("model", config.DEFAULT_MODEL) if topic else config.DEFAULT_MODEL
    cli_model = agentapi.map_model(topic_model)
    conv_id = topic.get("conversation_id") if topic else None
    conv_display = f"`{conv_id}`" if conv_id else "`Not started (Fresh)`"
    last_step = topic.get("last_synced_step_index", 0) if topic else 0

    thread_label = (
        f"Topic ID: `{thread_id}` (`{topic_name}`)"
        if thread_id > 0
        else f"General Thread (`{topic_name}`)"
    )

    cpu_pct = psutil.cpu_percent(interval=None)
    mem = psutil.virtual_memory()
    try:
        disk_target = str(config.PROJECT_DIR) if config.PROJECT_DIR.exists() else "/"
        disk = psutil.disk_usage(disk_target)
        disk_free_gb = disk.free // (1024**3)
        disk_percent = disk.percent
    except Exception:
        disk_free_gb = 0
        disk_percent = 0

    _topic_queue_status = task_registry.status(thread_id, chat_id=chat_id)
    active_tasks = task_registry.count()
    queued_tasks = task_registry.queued_count()

    stt_loaded = stt.is_model_loaded()
    stt_status = "Ready in RAM 🟢" if stt_loaded else "Idle / Standby 💤"

    profile = parse_agent_profile(config.PROJECT_DIR)
    safe_profile_name = profile.name.replace("`", "")
    safe_profile_source = profile.source.replace("`", "")
    profile_archetype_line = (
        f"• Archetype: `{profile.archetype.replace('`', '')}`\n"
        if profile.archetype
        else ""
    )

    msg = (
        "📊 *Assistant & Gateway Status Report*\n"
        "────────────────────────\n"
        "🤖 *Agent Profile:*\n"
        f"• Persona: `{safe_profile_name}`\n"
        f"{profile_archetype_line}"
        f"• Identity Source: `{safe_profile_source}`\n\n"
        "📁 *Active Target Project:*\n"
        f"• Target Project: `{ws_name}`\n"
        f"• Path: `{ws_path}`\n"
        f"• Project ID: `{project_id}`\n\n"
        "💬 *Active Session:*\n"
        f"• Thread: {thread_label}\n"
        f"• AI Model: `{topic_model}` (`{cli_model}`)\n"
        f"• Conversation ID: {conv_display}\n"
        f"• Completed Steps: `{last_step}`\n\n"
        "🖥️ *VPS & Voice Transcriber Status:*\n"
        f"• CPU Usage: `{cpu_pct}%`\n"
        f"• Memory: `{mem.percent}%` (Used: `{mem.used // (1024**2)}MB` / Free: `{mem.available // (1024**2)}MB`)\n"
        f"• Disk Free: `{disk_free_gb}GB` ({disk_percent}% used)\n"
        f"• Active Agent Tasks: `{active_tasks}` active\n"
        f"• Queued Tasks: `{queued_tasks}` waiting\n"
        f"• Voice Transcriber: `{config.WHISPER_MODEL}` (`{config.WHISPER_DEVICE}`) — `{stt_status}`"
    )

    await safe_reply(update.message, msg)
