import psutil
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest
from telegram.ext import ContextTypes
from telegram.constants import ParseMode

from .. import config
from .. import db
from .. import agentapi
from .. import projects
from .. import stt
from ..auth import check_auth
from ..identity import parse_agent_profile
from ..tasks import registry as task_registry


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
        f"👋 *Halo! Saya {safe_agent_name}{safe_archetype}, asisten Antigravity kamu.*\n"
        "────────────────────────\n"
        f"Saat ini kita terhubung langsung ke workspace:\n"
        f"📁 `{safe_ws_name}` (`{safe_ws_path}`)\n\n"
        "Kamu bisa langsung ketik instruksi koding, upload file/foto, atau kirim rekaman suara (Voice Note).\n\n"
        "💡 Butuh bantuan perintah? Ketik `/help` ya!"
    )
    try:
        await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)
    except BadRequest:
        await update.message.reply_text(msg.replace("*", "").replace("`", "").replace("_", ""))


async def help_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    safe_ws_name = config.PROJECT_DIR.name.replace("`", "")
    safe_ws_path = str(config.PROJECT_DIR).replace("`", "")

    msg = (
        "📖 *Panduan Penggunaan Asisten (Single-Project)*\n"
        "────────────────────────\n"
        f"Semua yang kita obrolkan di sini otomatis dikerjakan langsung pada Single-Project workspace `{safe_ws_name}` (`{safe_ws_path}`).\n\n"
        "🎯 *Perintah Utama:*\n"
        "• `/new [judul]` — Buka topik/sesi baru untuk task terpisah\n"
        "• `/status` — Intip kondisi VPS, resource, & sesi aktif\n"
        "• `/model` — Ganti model AI (Flash Lite / Flash / Pro)\n"
        "• `/clear` — Reset memori obrolan di topik ini (mulai fresh)\n"
        "• `/stop` — Batalkan tugas yang sedang berjalan\n"
        "• `/delete` — Hapus topik ini beserta memorinya permanen\n\n"
        "🎙️ *Tips Praktis:*\n"
        "• Malas ngetik panjang? Kirim Voice Note aja, otomatis saya transkripsikan!\n"
        "• Mau kirim gambar/dokumen? Langsung upload, otomatis masuk ke folder `uploads/`."
    )
    try:
        await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)
    except BadRequest:
        await update.message.reply_text(msg.replace("*", "").replace("`", "").replace("_", ""))


async def create_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    safe_ws_name = config.PROJECT_DIR.name.replace("`", "")
    safe_ws_path = str(config.PROJECT_DIR).replace("`", "")

    msg = (
        "ℹ️ *Mode Single-Project (Single-Workspace) Aktif*\n"
        "────────────────────────\n"
        "Kita sudah berada di mode Single-Project yang terkunci pada:\n"
        f"📁 `{safe_ws_name}` (`{safe_ws_path}`)\n\n"
        "Kamu tidak perlu `/create` workspace lagi. Cukup ketik `/new [judul]` untuk membuat sesi thread baru ya!"
    )
    try:
        await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)
    except BadRequest:
        await update.message.reply_text(msg.replace("*", "").replace("`", "").replace("_", ""))


async def new_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id
    origin_thread = update.message.message_thread_id or 0

    current_topic = await db.get_topic(chat_id, origin_thread) if origin_thread > 0 else None
    model = (
        current_topic.get("model", config.DEFAULT_MODEL) if current_topic else config.DEFAULT_MODEL
    )

    args = context.args or []
    custom_title = " ".join(args).strip() if args else ""
    topic_name = custom_title if custom_title else f"{config.PROJECT_DIR.name} (Sesi Baru)"
    target_workspace = str(config.PROJECT_DIR)

    created_topic = False
    thread_id = 0

    try:
        topic = await context.bot.create_forum_topic(chat_id=chat_id, name=topic_name)
        thread_id = topic.message_thread_id
        created_topic = True
    except Exception as e:
        config.logger.warning("Gagal membuat forum topic pada /new: %s", e)
        thread_id = origin_thread

    # Save new session topic (lazy conversation initialization)
    await db.save_topic(
        thread_id=thread_id,
        chat_id=chat_id,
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
            f"🚀 *Sesi Baru Siap:* `{safe_topic_name}`\n"
            "────────────────────────\n"
            f"• Workspace: `{safe_ws_name}`\n"
            f"• Path: `{safe_workspace}`\n"
            f"• AI Model: `{model}`\n"
            f"• Topic ID: `{thread_id}`\n\n"
        )
        confirm_msg = (
            f"✅ Sesi baru `{safe_topic_name}` sudah dibuat di tab sebelah untuk workspace `{safe_ws_name}`!\n"
            "Silakan buka topiknya ya."
        )

        try:
            await context.bot.send_message(
                chat_id=chat_id,
                message_thread_id=thread_id,
                text=welcome_msg,
                parse_mode=ParseMode.MARKDOWN,
            )
        except BadRequest:
            await context.bot.send_message(
                chat_id=chat_id,
                message_thread_id=thread_id,
                text=welcome_msg.replace("*", "").replace("`", ""),
            )

        if origin_thread != thread_id:
            try:
                await update.message.reply_text(confirm_msg, parse_mode=ParseMode.MARKDOWN)
            except BadRequest:
                await update.message.reply_text(confirm_msg.replace("*", "").replace("`", ""))
    else:
        status_msg = (
            f"✅ Sesi baru untuk workspace `{safe_ws_name}` aktif di thread ini!\n"
            f"• Model: `{model}`\n\n"
            "Ketik instruksi teks atau kirim Voice Note untuk mulai coding bareng!"
        )
        try:
            await update.message.reply_text(status_msg, parse_mode=ParseMode.MARKDOWN)
        except BadRequest:
            await update.message.reply_text(status_msg.replace("*", "").replace("`", ""))


async def bind_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    safe_ws_name = config.PROJECT_DIR.name.replace("`", "")
    safe_ws_path = str(config.PROJECT_DIR).replace("`", "")

    msg = (
        "ℹ️ *Mode Single-Project (Single-Workspace) Aktif*\n"
        "────────────────────────\n"
        "Semua sesi otomatis terhubung ke mode Single-Project workspace:\n"
        f"📁 `{safe_ws_name}` (`{safe_ws_path}`)\n\n"
        "Perintah `/bind` dinonaktifkan. Langsung ketik `/new [judul]` untuk mulai sesi baru ya!"
    )
    try:
        await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)
    except BadRequest:
        await update.message.reply_text(msg.replace("*", "").replace("`", ""))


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
            await update.message.reply_text(
                f"⚠️ Model `{target_model}` tidak valid. Pilihan: `flash_lite`, `flash`, `pro`.",
                parse_mode=ParseMode.MARKDOWN,
            )
            return

        if not topic:
            default_name = "General" if thread_id == 0 else f"Topic {thread_id}"
            await db.save_topic(
                thread_id=thread_id,
                chat_id=chat_id,
                topic_name=default_name,
                workspace_path=str(config.PROJECT_DIR),
                conversation_id=None,
                model=target_model,
                last_synced_step_index=0,
            )
        else:
            await db.update_topic_model(thread_id, target_model)
        await update.message.reply_text(
            f"✅ Model untuk topic ini diubah ke: `{target_model}`", parse_mode=ParseMode.MARKDOWN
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

    await update.message.reply_text(
        f"⚙️ *Pengaturan Model AI*\n\n"
        f"Saat ini kita pakai model: `{current_model}`\n"
        "Pilih model yang mau digunakan untuk topik ini:",
        reply_markup=reply_markup,
        parse_mode=ParseMode.MARKDOWN,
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
                thread_id=thread_id,
                chat_id=chat_id,
                topic_name=default_name,
                workspace_path=str(config.PROJECT_DIR),
                conversation_id=None,
                model=selected_model,
                last_synced_step_index=0,
            )
        else:
            await db.update_topic_model(thread_id, selected_model)

        await query.edit_message_text(
            f"✅ Mantap! Model untuk topik ini diubah ke: `{selected_model}`",
            parse_mode=ParseMode.MARKDOWN,
        )


async def stop_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    thread_id = update.message.message_thread_id or 0
    task_registry.pause_concurrency(thread_id)
    was_active = task_registry.is_active(thread_id)
    drained = task_registry.drain(thread_id)

    if was_active and drained > 0:
        await update.message.reply_text(
            f"🛑 Siap, tugas aktif dan {drained} antreannya sudah saya hentikan!"
        )
    elif drained > 0:
        await update.message.reply_text(f"🛑 {drained} antrean tugas berhasil dibatalkan.")
    elif was_active:
        await update.message.reply_text("🛑 Siap, tugas aktif sudah saya hentikan!")
    else:
        await update.message.reply_text(
            "ℹ️ Santai, saat ini tidak ada tugas yang lagi berjalan kok."
        )


async def clear_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id
    thread_id = update.message.message_thread_id or 0

    task_registry.drain(thread_id)
    task_registry.pause_concurrency(thread_id)

    topic = await db.get_topic(chat_id, thread_id)
    if not topic:
        default_name = "General" if thread_id == 0 else f"Topic {thread_id}"
        await db.save_topic(
            thread_id=thread_id,
            chat_id=chat_id,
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

    await db.update_last_synced_step(thread_id, 0)
    await db.update_conversation_id(thread_id, None)
    await update.message.reply_text(
        "🧹 Beres! Riwayat obrolan di topik ini sudah dibersihkan. Kita mulai dari sesi fresh ya!",
        parse_mode=ParseMode.MARKDOWN,
    )


async def delete_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id
    thread_id = update.message.message_thread_id or 0

    if thread_id == 0:
        await update.message.reply_text(
            "⚠️ Thread General tidak dapat dihapus. Gunakan `/delete` di dalam topic yang ingin dihapus."
        )
        return

    topic = await db.get_topic(chat_id, thread_id)
    topic_name = topic["topic_name"] if topic else f"Topic {thread_id}"
    conv_id = topic.get("conversation_id") if topic else None

    # Stop active agent task if any
    task_registry.cancel(thread_id)

    # Delete conversation from disk if present
    if conv_id:
        try:
            await agentapi.delete_conversation(conv_id)
        except Exception as e:
            config.logger.warning("Failed to delete conversation %s: %s", conv_id, e)

    # Delete topic from database
    await db.delete_topic(thread_id)

    # Delete forum topic from Telegram DM
    try:
        await context.bot.delete_forum_topic(chat_id=chat_id, message_thread_id=thread_id)
    except Exception as e:
        config.logger.warning("Gagal delete_forum_topic %d di Telegram: %s", thread_id, e)

    # Inform user in General
    safe_topic_name = topic_name.replace("`", "")
    del_msg = f"🗑️ Topik `{safe_topic_name}` (ID: `{thread_id}`) dan seluruh memorinya sudah dihapus permanen."
    try:
        await context.bot.send_message(chat_id=chat_id, text=del_msg, parse_mode=ParseMode.MARKDOWN)
    except Exception:
        try:
            await context.bot.send_message(chat_id=chat_id, text=del_msg.replace("`", ""))
        except Exception:
            pass


async def list_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    safe_ws_name = config.PROJECT_DIR.name.replace("`", "")

    msg = (
        "ℹ️ *Mode Single-Workspace Aktif*\n"
        "────────────────────────\n"
        f"Semua obrolan kita terpusat di workspace `{safe_ws_name}`.\n\n"
        "Ketik `/status` untuk melihat ringkasan sesi aktif dan kondisi server!"
    )
    try:
        await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)
    except BadRequest:
        await update.message.reply_text(msg.replace("*", "").replace("`", ""))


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
    conv_display = f"`{conv_id}`" if conv_id else "`Belum dimulai (Fresh)`"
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

    active_tasks = task_registry.count()
    queued_tasks = task_registry.queued_count()

    stt_loaded = stt.is_model_loaded()
    stt_status = "Siap di RAM 🟢" if stt_loaded else "Idle / Standby 💤"

    profile = parse_agent_profile(config.PROJECT_DIR)
    safe_profile_name = profile.name.replace("`", "")
    safe_profile_source = profile.source.replace("`", "")
    profile_archetype_line = (
        f"• Archetype: `{profile.archetype.replace('`', '')}`\n"
        if profile.archetype
        else ""
    )

    msg = (
        "📊 *Laporan Status Asisten & Server*\n"
        "────────────────────────\n"
        "🤖 *Agent Profile:*\n"
        f"• Persona: `{safe_profile_name}`\n"
        f"{profile_archetype_line}"
        f"• Identity Source: `{safe_profile_source}`\n\n"
        "📁 *Workspace Aktif:*\n"
        f"• Workspace: `{ws_name}`\n"
        f"• Path: `{ws_path}`\n"
        f"• Workspace ID: `{project_id}`\n\n"
        "💬 *Sesi Obrolan Ini:*\n"
        f"• Thread: {thread_label}\n"
        f"• AI Model: `{topic_model}` (`{cli_model}`)\n"
        f"• Conversation ID: {conv_display}\n"
        f"• Langkah Selesai: `{last_step}`\n\n"
        "🖥️ *Kondisi VPS & STT:*\n"
        f"• CPU Usage: `{cpu_pct}%`\n"
        f"• Memory: `{mem.percent}%` (Used: `{mem.used // (1024**2)}MB` / Free: `{mem.available // (1024**2)}MB`)\n"
        f"• Disk Free: `{disk_free_gb}GB` ({disk_percent}% used)\n"
        f"• Active Agent Tasks: `{active_tasks}` aktif\n"
        f"• Queued Tasks: `{queued_tasks}` menunggu\n"
        f"• Whisper STT: `{config.WHISPER_MODEL}` (`{config.WHISPER_DEVICE}`) — `{stt_status}`"
    )

    try:
        await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)
    except BadRequest:
        plain_msg = msg.replace("*", "").replace("`", "").replace("_", "")
        await update.message.reply_text(plain_msg)
