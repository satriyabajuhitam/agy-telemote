import os
import asyncio
from pathlib import Path
from typing import Optional
import psutil
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.error import BadRequest
from telegram.ext import ContextTypes
from telegram.constants import ParseMode

from .. import config
from .. import db
from .. import agentapi
from ..auth import check_auth
from ..tasks import registry as task_registry



import re

def sanitize_workspace_name(name: str) -> str:
    clean = re.sub(r'[^a-zA-Z0-9_\-]', '', name.replace(' ', '-'))
    return clean.lower()

def resolve_workspace_path(raw_path: str) -> Optional[Path]:
    raw_path = raw_path.strip()
    if not raw_path:
        return None

    if raw_path.lower() in ["scratch", "no project", "none", "noproject", "default", "general"]:
        return None

    resolved_root = config.DEFAULT_WORKSPACE_ROOT.resolve()

    candidate = Path(raw_path)
    if candidate.is_absolute():
        candidate_resolved = candidate.resolve()
        if candidate_resolved.is_dir() and candidate_resolved.is_relative_to(resolved_root):
            return candidate_resolved
        return None

    root_candidate = (resolved_root / raw_path).resolve()
    if not root_candidate.is_relative_to(resolved_root):
        return None

    if root_candidate.is_dir():
        return root_candidate

    return None

async def start_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    msg = (
        "🤖 *Antigravity Telegram Gateway*\n"
        "────────────────────────\n"
        "Siap digunakan! Sesi ini berjalan di mode *No Project (Scratch)*.\n\n"
        "Silakan langsung ketik instruksi atau kirim Voice Note untuk mulai coding.\n\n"
        "💡 Ketik `/help` untuk panduan fitur & perintah."
    )
    await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)

async def help_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    msg = (
        "📖 *Panduan Penggunaan Antigravity Gateway*\n"
        "────────────────────────\n\n"
        "1️⃣ *Mode Default: No Project (Conversations)*\n"
        "Anda TIDAK wajib membuat project. Kapan saja Anda mengirim pesan di thread percakapan atau membuat thread baru di No Project, bot otomatis berjalan di mode Conversations (luar project).\n\n"
        "2️⃣ *Manajemen Project & Thread Sesi*\n"
        "• Buat project baru di VPS: ketik `/create <nama_project>` (contoh: `/create my-service`).\n"
        "• Buat sesi thread baru: ketik `/new [judul_sesi]` (ikut project aktif, atau di conversations jika di no project).\n"
        "• Hubungkan project yang sudah ada: ketik `/bind <nama_folder>` (contoh: `/bind tele-gateway`).\n\n"
        "3️⃣ *Voice Note (Speech-to-Text)*\n"
        "Kirim rekaman suara (Voice Note) langsung di dalam topic. Audio ditranskripsikan secara on-device di CPU VPS tanpa kirim data ke pihak ketiga.\n\n"
        "4️⃣ *Gestur Native Telegram*\n"
        "• **Tombol 'New Topic'**: Buat thread baru kapan saja. Bot langsung siap di mode Conversations dengan opsi tombol project.\n"
        "• **Hapus Topic**: Gunakan `/delete` di dalam topic atau hapus thread di Telegram.\n\n"
        "5️⃣ *Mengganti Model AI*\n"
        "Ketik `/model` di dalam topic untuk memilih model AI (`flash_lite`, `flash`, `pro`) via tombol interaktif.\n\n"
        "6️⃣ *Membatalkan Eksekusi*\n"
        "Ketik `/stop` kapan saja untuk membatalkan proses agent yang sedang aktif."
    )
    await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)

async def create_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    args = context.args or []
    if not args:
        await update.message.reply_text(
            "⚠️ Format salah. Gunakan: `/create <nama_project>`\nContoh: `/create my-service`",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    raw_name = " ".join(args).strip()
    slug_name = sanitize_workspace_name(raw_name)
    if not slug_name:
        await update.message.reply_text("⚠️ Nama workspace tidak valid.", parse_mode=ParseMode.MARKDOWN)
        return

    workspace_path = config.DEFAULT_WORKSPACE_ROOT / slug_name
    if workspace_path.exists():
        await update.message.reply_text(
            f"⚠️ Folder `{slug_name}` sudah ada di `{config.DEFAULT_WORKSPACE_ROOT}`.\n"
            f"Gunakan `/bind {slug_name}` jika ingin menghubungkan ke project ini, atau gunakan nama lain.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    os.makedirs(workspace_path, exist_ok=True)

    chat_id = update.effective_chat.id
    origin_thread = update.message.message_thread_id or 0
    created_topic = False
    thread_id = 0

    try:
        topic = await context.bot.create_forum_topic(chat_id=chat_id, name=raw_name)
        thread_id = topic.message_thread_id
        created_topic = True
    except Exception as e:
        config.logger.warning("Gagal membuat forum topic pada /create: %s", e)
        thread_id = origin_thread

    model = config.DEFAULT_MODEL
    # Save topic with lazy conversation initialization on first user message
    await db.save_topic(
        thread_id=thread_id,
        chat_id=chat_id,
        topic_name=raw_name,
        workspace_path=str(workspace_path),
        conversation_id=None,
        model=model
    )

    if created_topic:
        welcome_topic_msg = (
            f"🚀 *Project '{raw_name}' Berhasil Dibuat!*\n\n"
            f"• **Path Direktori**: `{workspace_path}`\n"
            f"• **Model Default**: `{model}`\n"
            f"• **Topic ID**: `{thread_id}`\n\n"
            f"Ketik instruksi teks atau kirim Voice Note di topic ini untuk mulai."
        )
        await context.bot.send_message(
            chat_id=chat_id,
            message_thread_id=thread_id,
            text=welcome_topic_msg,
            parse_mode=ParseMode.MARKDOWN
        )

        if origin_thread != thread_id:
            await update.message.reply_text(
                f"✅ Project *{raw_name}* berhasil dibuat di DM!\n"
                f"Silakan buka tab topic *{raw_name}* untuk berinteraksi.",
                parse_mode=ParseMode.MARKDOWN
            )
    else:
        await update.message.reply_text(
            f"✅ Project *{raw_name}* berhasil dibuat dan aktif di chat ini!\n\n"
            f"• **Path**: `{workspace_path}`\n"
            f"• **Model**: `{model}`\n\n"
            f"Silakan langsung ketik instruksi atau kirim Voice Note.",
            parse_mode=ParseMode.MARKDOWN
        )

async def new_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id
    origin_thread = update.message.message_thread_id or 0

    # Get current topic context
    current_topic = await db.get_topic(chat_id, origin_thread) if origin_thread > 0 else None
    current_ws = current_topic.get("workspace_path") if current_topic else ""

    # Check if current topic is linked to an existing project workspace
    has_project = bool(current_ws and os.path.isdir(current_ws))
    target_workspace = current_ws if has_project else ""
    model = current_topic.get("model", config.DEFAULT_MODEL) if current_topic else config.DEFAULT_MODEL

    args = context.args or []
    custom_title = " ".join(args).strip() if args else ""

    if has_project:
        project_name = Path(current_ws).name
        topic_name = custom_title if custom_title else f"{project_name} (Sesi Baru)"
    else:
        topic_name = custom_title if custom_title else "Conversation"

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
        model=model
    )

    if created_topic:
        if has_project:
            welcome_msg = (
                f"🧵 *Sesi Thread Baru: '{topic_name}'*\n"
                f"────────────────────────\n"
                f"• **Project**: `{Path(target_workspace).name}`\n"
                f"• **Path**: `{target_workspace}`\n"
                f"• **Model**: `{model}`\n"
                f"• **Topic ID**: `{thread_id}`\n\n"
                f"Sesi thread baru untuk project ini telah siap. Silakan ketik instruksi atau kirim Voice Note!"
            )
            confirm_msg = (
                f"✅ Sesi thread baru *{topic_name}* berhasil dibuat untuk project *{Path(target_workspace).name}*!\n"
                f"Silakan buka tab topic tersebut."
            )
        else:
            welcome_msg = (
                f"💬 *Sesi Percakapan Baru (Conversations)*\n"
                f"────────────────────────\n"
                f"• **Mode**: No Project (Conversations)\n"
                f"• **Model**: `{model}`\n"
                f"• **Topic ID**: `{thread_id}`\n\n"
                f"Sesi percakapan bebas tanpa project telah siap. Silakan ketik instruksi atau kirim Voice Note!"
            )
            confirm_msg = (
                f"✅ Sesi thread percakapan baru *{topic_name}* berhasil dibuat di Conversations!\n"
                f"Silakan buka tab topic tersebut."
            )

        await context.bot.send_message(
            chat_id=chat_id,
            message_thread_id=thread_id,
            text=welcome_msg,
            parse_mode=ParseMode.MARKDOWN
        )

        if origin_thread != thread_id:
            await update.message.reply_text(
                confirm_msg,
                parse_mode=ParseMode.MARKDOWN
            )
    else:
        mode_desc = f"project *{Path(target_workspace).name}*" if has_project else "*Conversations*"
        await update.message.reply_text(
            f"✅ Sesi baru untuk {mode_desc} aktif di thread ini!\n"
            f"• **Model**: `{model}`\n\n"
            f"Ketik instruksi teks atau kirim Voice Note untuk mulai.",
            parse_mode=ParseMode.MARKDOWN
        )

async def bind_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    args = context.args or []
    if not args:
        await update.message.reply_text(
            "⚠️ Format salah. Gunakan: `/bind <nama_folder | path>`\nContoh: `/bind tele-gateway` atau `/bind test-tele`",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    raw_path = args[0].strip()
    target_path = resolve_workspace_path(raw_path)

    if not target_path:
        await update.message.reply_text(
            f"❌ Direktori `{raw_path}` tidak ditemukan di `{config.DEFAULT_WORKSPACE_ROOT}`.\n"
            f"Pastikan nama folder benar, atau buat baru dengan `/new {raw_path}`.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    chat_id = update.effective_chat.id
    origin_thread = update.message.message_thread_id or 0
    topic_name = target_path.name
    model = config.DEFAULT_MODEL

    # If called inside an existing topic already bound to this exact workspace, inform user
    existing_topic = await db.get_topic(chat_id, origin_thread) if origin_thread > 0 else None
    if origin_thread > 0 and existing_topic is not None and existing_topic.get("workspace_path") == str(target_path):
        await update.message.reply_text(
            f"ℹ️ Topic ini sudah terhubung ke `{target_path}`.\n"
            f"Ketik instruksi teks atau kirim Voice Note untuk mulai berinteraksi.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    created_topic = False
    adopted_existing = False
    thread_id = 0

    # If inside an unlinked topic created manually in Telegram, rename and adopt it
    if origin_thread > 0 and existing_topic is None:
        try:
            await context.bot.edit_forum_topic(chat_id=chat_id, message_thread_id=origin_thread, name=topic_name)
            thread_id = origin_thread
            adopted_existing = True
        except Exception as e:
            config.logger.warning("Gagal edit_forum_topic: %s. Mencoba create_forum_topic baru.", e)
            adopted_existing = False

    # In General (origin_thread == 0), or inside another bound topic: automatically spawn a new forum topic thread
    if not adopted_existing:
        try:
            topic = await context.bot.create_forum_topic(chat_id=chat_id, name=topic_name)
            thread_id = topic.message_thread_id
            created_topic = True
        except Exception as e:
            config.logger.warning("Gagal membuat forum topic pada /bind: %s", e)
            thread_id = origin_thread
            created_topic = False

    # Save to database with lazy conversation initialization
    await db.save_topic(
        thread_id=thread_id,
        chat_id=chat_id,
        topic_name=topic_name,
        workspace_path=str(target_path),
        conversation_id=None,
        model=model
    )

    if created_topic:
        welcome_topic_msg = (
            f"🔗 *Workspace '{topic_name}' Berhasil Dihubungkan!*\n\n"
            f"• **Path Direktori**: `{target_path}`\n"
            f"• **Model Default**: `{model}`\n"
            f"• **Topic ID**: `{thread_id}`\n\n"
            f"Ketik pesan teks atau kirim Voice Note di topic ini untuk mulai coding."
        )
        await context.bot.send_message(
            chat_id=chat_id,
            message_thread_id=thread_id,
            text=welcome_topic_msg,
            parse_mode=ParseMode.MARKDOWN
        )

        if origin_thread != thread_id:
            await update.message.reply_text(
                f"✅ Topic baru *{topic_name}* berhasil dibuat di DM!\n"
                f"Silakan buka tab topic *{topic_name}* untuk mulai berinteraksi.",
                parse_mode=ParseMode.MARKDOWN
            )
    elif adopted_existing:
        await update.message.reply_text(
            f"🔗 Topic ini berhasil diubah namanya menjadi *{topic_name}* dan dihubungkan ke:\n"
            f"• **Path**: `{target_path}`\n"
            f"• **Model**: `{model}`\n\n"
            f"Ketik pesan teks atau kirim Voice Note di sini untuk mulai coding.",
            parse_mode=ParseMode.MARKDOWN
        )
    else:
        thread_desc = f"Topic `{thread_id}`" if thread_id else "General Thread"
        await update.message.reply_text(
            f"🔗 *{thread_desc}* berhasil di-bind ke:\n"
            f"• **Path**: `{target_path}`\n"
            f"• **Nama**: `{topic_name}`\n\n"
            f"Sekarang pesan di sini akan diarahkan ke workspace ini.",
            parse_mode=ParseMode.MARKDOWN
        )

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
                parse_mode=ParseMode.MARKDOWN
            )
            return

        if topic:
            await db.update_topic_model(thread_id, target_model)
        await update.message.reply_text(
            f"✅ Model untuk topic ini diubah ke: *{target_model}*",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    # Tampilkan inline buttons
    keyboard = [
        [
            InlineKeyboardButton("⚡ Flash Lite", callback_data="model_select:flash_lite"),
            InlineKeyboardButton("🚀 Flash", callback_data="model_select:flash"),
            InlineKeyboardButton("🧠 Pro", callback_data="model_select:pro"),
        ]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    await update.message.reply_text(
        f"⚙️ *Pengaturan Model Antigravity*\n\n"
        f"Model aktif saat ini: *{current_model}*\n"
        f"Pilih model yang ingin digunakan untuk topic ini:",
        reply_markup=reply_markup,
        parse_mode=ParseMode.MARKDOWN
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
        if topic:
            await db.update_topic_model(thread_id, selected_model)

        await query.edit_message_text(
            f"✅ Model untuk topic ini berhasil diubah ke: *{selected_model}*",
            parse_mode=ParseMode.MARKDOWN
        )

async def stop_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    thread_id = update.message.message_thread_id or 0
    from .messages import active_interactions
    active_interactions.pop(thread_id, None)
    task_registry.pause_concurrency(thread_id)
    was_active = task_registry.is_active(thread_id)
    drained = task_registry.drain(thread_id)

    if was_active and drained > 0:
        await update.message.reply_text(
            f"🛑 Tugas aktif & {drained} antrean dibatalkan."
        )
    elif drained > 0:
        await update.message.reply_text(
            f"🛑 {drained} antrean dibatalkan."
        )
    elif was_active:
        await update.message.reply_text("🛑 Tugas berhasil disetop.")
    else:
        await update.message.reply_text("ℹ️ Tidak ada tugas aktif.")

async def clear_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id
    thread_id = update.message.message_thread_id or 0

    from .messages import active_interactions
    active_interactions.pop(thread_id, None)
    task_registry.drain(thread_id)
    task_registry.pause_concurrency(thread_id)

    topic = await db.get_topic(chat_id, thread_id)
    if not topic:
        await update.message.reply_text("⚠️ Topic ini belum terdaftar di gateway. Gunakan `/new` atau `/bind`.")
        return

    old_conv_id = topic.get("conversation_id")
    if old_conv_id:
        try:
            await agentapi.delete_conversation(old_conv_id)
        except Exception as e:
            config.logger.warning("Failed to delete old conversation %s: %s", old_conv_id, e)

    await db.update_last_synced_step(thread_id, 0)
    await db.update_conversation_id(thread_id, None)
    await update.message.reply_text(
        "✨ Obrolan dibersihkan! Sesi percakapan baru akan dimulai pada pesan berikutnya.",
        parse_mode=ParseMode.MARKDOWN
    )

async def delete_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id
    thread_id = update.message.message_thread_id or 0

    if thread_id == 0:
        await update.message.reply_text("⚠️ Thread General tidak dapat dihapus. Gunakan `/delete` di dalam topic yang ingin dihapus.")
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
    try:
        await context.bot.send_message(
            chat_id=chat_id,
            text=f"🗑️ Thread *{topic_name}* (ID: `{thread_id}`) dan sesinya berhasil dihapus permanen.",
            parse_mode=ParseMode.MARKDOWN
        )
    except Exception:
        pass

async def list_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id
    topics = await db.list_topics(chat_id)

    if not topics:
        await update.message.reply_text(
            "Belum ada topic atau workspace yang terdaftar.\n"
            "Buat project baru dengan `/create <nama_project>`.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    async def verify_topic(t: dict) -> tuple[dict, bool]:
        tid = t["thread_id"]
        if tid == 0:
            return t, True
        try:
            await context.bot.edit_forum_topic(
                chat_id=chat_id,
                message_thread_id=tid,
                name=t["topic_name"][:128]
            )
            return t, True
        except BadRequest as e:
            msg = (e.message or "").lower()
            if "topic_id_invalid" in msg or "thread not found" in msg or "not found" in msg:
                config.logger.info("Topic %d no longer exists in Telegram (%s). Pruning from DB.", tid, e.message)
                await db.delete_topic(tid)
                return t, False
            return t, True
        except Exception as e:
            config.logger.warning("Error verifying topic %d: %s", tid, e)
            return t, True

    # Validate existing topics against Telegram in parallel
    results = await asyncio.gather(*(verify_topic(t) for t in topics))
    active_topics = [t for t, is_alive in results if is_alive]

    if not active_topics:
        await update.message.reply_text(
            "Belum ada thread yang aktif di Telegram.\n"
            "Buat project baru dengan `/create <nama_project>`.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    lines = ["📁 *Daftar Thread Telegram:*"]
    current_thread = update.message.message_thread_id or 0

    for t in active_topics:
        tid = t["thread_id"]
        tname = t["topic_name"]
        wpath = t.get("workspace_path") or ""
        model = t.get("model", config.DEFAULT_MODEL)
        cid = t.get("conversation_id") or "Pending"
        conv_short = f"`{cid[:8]}...`" if len(cid) > 8 else f"`{cid}`"

        is_current = " (👉 Aktif di sini)" if tid == current_thread else ""
        thread_label = f"Topic ID: `{tid}`" if tid > 0 else "General Thread"
        ws_label = f"`{wpath}`" if wpath else "_No Project (Conversations)_"

        safe_tname = tname.replace("*", "\\*").replace("_", "\\_")

        lines.append(
            f"\n• *{safe_tname}*{is_current}\n"
            f"  {thread_label} | Model: `{model}`\n"
            f"  Workspace: {ws_label}\n"
            f"  Conv: {conv_short}"
        )

    full_text = "\n".join(lines)
    try:
        await update.message.reply_text(full_text, parse_mode=ParseMode.MARKDOWN)
    except BadRequest:
        await update.message.reply_text(full_text)


async def status_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    cpu_pct = psutil.cpu_percent(interval=0.5)
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage("/")

    active_tasks_count = task_registry.count()

    msg = (
        "📊 *Status Gateway & Server VPS*\n\n"
        f"• **CPU Usage**: `{cpu_pct}%`\n"
        f"• **Memory**: `{mem.percent}%` (Used: `{mem.used // (1024**2)}MB` / Free: `{mem.available // (1024**2)}MB`)\n"
        f"• **Disk Root**: `{disk.percent}%` (Free: `{disk.free // (1024**3)}GB`)\n"
        f"• **Active Agent Tasks**: `{active_tasks_count}` running\n"
        f"• **Default Model**: `{config.DEFAULT_MODEL}`\n"
        f"• **Whisper STT**: `{config.WHISPER_MODEL}` (`{config.WHISPER_DEVICE}`)\n"
    )
    await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)
