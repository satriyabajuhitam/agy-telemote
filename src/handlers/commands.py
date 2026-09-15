import os
import asyncio
import shutil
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

def _check_auth(update: Update) -> bool:
    user = update.effective_user
    if not user or not config.is_user_allowed(user.id):
        return False
    return True

def resolve_workspace_path(raw_path: str) -> Optional[Path]:
    """
    Resolves a workspace path flexibly:
    1. Absolute path if it exists
    2. Subfolder in DEFAULT_WORKSPACE_ROOT (/srv/agy-workspaces/<raw_path>)
    3. Relative path from current directory
    """
    raw_path = raw_path.strip()
    if not raw_path:
        return None

    candidate = Path(raw_path)
    if candidate.is_absolute() and candidate.is_dir():
        return candidate

    root_candidate = config.DEFAULT_WORKSPACE_ROOT / raw_path
    if root_candidate.is_dir():
        return root_candidate

    resolved = candidate.resolve()
    if resolved.is_dir():
        return resolved

    return None

async def start_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_auth(update) or not update.message:
        return

    msg = (
        "🤖 *Antigravity Telegram Gateway*\n"
        "────────────────────────\n"
        "Remote-control Antigravity AI Agent langsung dari Telegram DM secara native, privat, dan sinkron.\n\n"
        "⚡ *Fitur Utama:*\n"
        "• **Native Runtime** — Langsung terhubung ke daemon Antigravity VPS tanpa API key eksternal.\n"
        "• **Topic DM Multi-Thread** — Setiap thread adalah sesi kerja mandiri yang sinkron 2 arah dengan Remote-Antigravity UI.\n"
        "• **Local Voice Note (STT)** — Rekam suara, langsung ditranskripsikan di CPU VPS (Faster-Whisper).\n\n"
        "🛠️ *Manajemen Thread & Workspace:*\n"
        "• `/new <nama>` — Buat project baru di VPS & buka thread Telegram\n"
        "• `/bind <nama>` — Hubungkan thread ke folder workspace yang sudah ada\n"
        "• `/delete` — Hapus thread Telegram & bersihkan sesi di Antigravity UI\n"
        "• `/list` — Daftar thread aktif (auto-prune jika thread dihapus)\n\n"
        "⚙️ *Kontrol Agent:*\n"
        "• `/model` — Ganti model AI (`⚡ Flash Lite` | `🚀 Flash` | `🧠 Pro`)\n"
        "• `/clear` — Reset konteks percakapan di thread saat ini\n"
        "• `/stop` — Batalkan eksekusi proses agent yang sedang aktif\n"
        "• `/status` — Monitor beban VPS (CPU, RAM, Disk, Active Tasks)\n"
        "• `/help` — Panduan lengkap fitur & gestur Telegram\n\n"
        "💡 *Tips:* Anda juga bisa langsung tap tombol **New Topic** bawaan Telegram untuk membuat thread baru!"
    )
    await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)

async def help_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_auth(update) or not update.message:
        return

    msg = (
        "📖 *Panduan Penggunaan Antigravity Gateway*\n"
        "────────────────────────\n\n"
        "1️⃣ *Membuat Project Baru*\n"
        "Ketik `/new my-app` di chat. Bot akan membuat folder `/srv/agy-workspaces/my-app` dan otomatis membuka topic baru *my-app* di DM Telegram.\n\n"
        "2️⃣ *Menghubungkan Workspace yang Sudah Ada*\n"
        "Ketik `/bind test-tele` (cukup nama foldernya). Bot otomatis membuat forum topic dan menghubungkannya ke folder tersebut.\n\n"
        "3️⃣ *Integrasi Gestur & Tombol Native Telegram*\n"
        "• **Tombol 'New Topic'**: Tap tombol bawaan Telegram untuk membuat thread. Bot akan menawarkan pilihan workspace yang tersedia.\n"
        "• **Rename Topic**: Ubah nama topic di Telegram kapan saja, bot langsung menyinkronkan nama thread ke database tanpa menyentuh file project.\n"
        "• **Hapus Topic**: Gunakan `/delete` di dalam topic atau hapus via Telegram. Bot otomatis membersihkan thread dan sesi di Remote-Antigravity (project VPS tetap aman).\n\n"
        "4️⃣ *Voice Note (Speech-to-Text)*\n"
        "Kirim rekaman suara (Voice Note) langsung di dalam topic. Audio ditranskripsikan secara on-device di VPS tanpa kirim data ke pihak ketiga.\n\n"
        "5️⃣ *Mengganti Model AI*\n"
        "Ketik `/model` di dalam topic untuk memilih model AI (`flash_lite`, `flash`, `pro`) via tombol interaktif.\n\n"
        "6️⃣ *Membatalkan Eksekusi*\n"
        "Jika agent sedang berpikir atau proses memakan waktu, ketik `/stop` untuk membatalkan proses dengan aman."
    )
    await update.message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)

async def new_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_auth(update) or not update.message:
        return

    args = context.args or []
    if not args:
        await update.message.reply_text(
            "⚠️ Format salah. Gunakan: `/new <nama_project>`\nContoh: `/new my-service`",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    raw_name = " ".join(args).strip()
    slug_name = raw_name.replace(" ", "-").lower()

    # Workspace directory
    workspace_path = config.DEFAULT_WORKSPACE_ROOT / slug_name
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
        config.logger.warning("Gagal membuat forum topic: %s", e)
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
            f"🚀 *Workspace '{raw_name}' Berhasil Diinisialisasi!*\n\n"
            f"• **Path Direktori**: `{workspace_path}`\n"
            f"• **Model Default**: `{model}`\n"
            f"• **Topic ID**: `{thread_id}`\n\n"
            f"Ketik instruksi teks atau kirim Voice Note di topic ini untuk mulai."
        )
        # Kirim pesan sambutan ke dalam topic baru
        await context.bot.send_message(
            chat_id=chat_id,
            message_thread_id=thread_id,
            text=welcome_topic_msg,
            parse_mode=ParseMode.MARKDOWN
        )

        # Beritahu di thread asal jika berbeda
        if origin_thread != thread_id:
            await update.message.reply_text(
                f"✅ Topic *{raw_name}* berhasil dibuat di DM!\n"
                f"Silakan buka tab topic *{raw_name}* untuk berinteraksi.",
                parse_mode=ParseMode.MARKDOWN
            )
    else:
        # Fallback jika topic tidak dibuat (misal di General)
        await update.message.reply_text(
            f"✅ Workspace *{raw_name}* berhasil dibuat dan aktif di chat ini!\n\n"
            f"• **Path**: `{workspace_path}`\n"
            f"• **Model**: `{model}`\n\n"
            f"Silakan langsung ketik instruksi atau kirim Voice Note.",
            parse_mode=ParseMode.MARKDOWN
        )

async def bind_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_auth(update) or not update.message:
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
    if not _check_auth(update) or not update.message:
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
    if not _check_auth(update):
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
    if not _check_auth(update) or not update.message:
        return

    thread_id = update.message.message_thread_id or 0
    cancelled = agentapi.cancel_active_task(thread_id)

    if cancelled:
        await update.message.reply_text("🛑 Eksekusi agent pada topic ini berhasil dihentikan.")
    else:
        await update.message.reply_text("ℹ️ Tidak ada proses agent yang sedang aktif di topic ini.")

async def clear_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id
    thread_id = update.message.message_thread_id or 0

    topic = await db.get_topic(chat_id, thread_id)
    if not topic:
        await update.message.reply_text("⚠️ Topic ini belum terdaftar di gateway. Gunakan `/new` atau `/bind`.")
        return

    workspace = topic["workspace_path"]
    model = topic.get("model", config.DEFAULT_MODEL)

    init_prompt = f"Conversation reset for workspace {workspace}. Fresh session started."
    try:
        new_conv_id = await agentapi.new_conversation(prompt=init_prompt, model=model, cwd=workspace)
        await db.update_conversation_id(thread_id, new_conv_id)
        await update.message.reply_text(
            f"🧹 Percakapan di-reset!\n• Sesi Baru ID: `{new_conv_id}`\n• Workspace: `{workspace}`",
            parse_mode=ParseMode.MARKDOWN
        )
    except Exception as e:
        await update.message.reply_text(f"❌ Gagal reset percakapan: `{e}`")

async def delete_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_auth(update) or not update.message:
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
    agentapi.cancel_active_task(thread_id)

    # Delete conversation session from Antigravity runtime (UI, summaries, & disk)
    if conv_id:
        await agentapi.delete_conversation(conv_id)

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
            text=f"🗑️ Thread *{topic_name}* (ID: `{thread_id}`) berhasil dihapus dari Telegram & Remote-Antigravity.\n"
                 f"_(File project di VPS tetap tersimpan aman)._",
            parse_mode=ParseMode.MARKDOWN
        )
    except Exception:
        pass

async def list_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id
    topics = await db.list_topics(chat_id)

    # Healthcheck: Auto-prune topics that were deleted in Telegram app and cleanup Antigravity sessions
    async def _validate_topic(t):
        tid = t["thread_id"]
        if tid == 0:
            return t
        try:
            await context.bot.edit_forum_topic(chat_id=chat_id, message_thread_id=tid, name=t["topic_name"])
            return t
        except BadRequest as e:
            if "topic_id_invalid" in str(e).lower() or "not found" in str(e).lower():
                conv_id = t.get("conversation_id")
                if conv_id:
                    await agentapi.delete_conversation(conv_id)
                await db.delete_topic(tid)
                config.logger.info("Auto-pruned deleted topic %d (%s) from DB and Antigravity runtime", tid, t["topic_name"])
                return None
            return t
        except Exception:
            return t

    if topics:
        results = await asyncio.gather(*(_validate_topic(t) for t in topics))
        topics = [r for r in results if r is not None]

    if not topics:
        await update.message.reply_text(
            "Belum ada topic atau workspace yang terdaftar.\n"
            "Buat project baru dengan `/new <nama_project>`.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

    lines = ["📁 *Daftar Workspace & Topic:*"]
    current_thread = update.message.message_thread_id or 0

    for t in topics:
        tid = t["thread_id"]
        tname = t["topic_name"]
        wpath = t["workspace_path"]
        model = t.get("model", config.DEFAULT_MODEL)
        cid = t.get("conversation_id") or "Pending"
        conv_short = f"`{cid[:8]}...`" if len(cid) > 8 else f"`{cid}`"

        is_current = " (👉 Aktif di sini)" if tid == current_thread else ""
        thread_label = f"Topic ID: `{tid}`" if tid > 0 else "General Thread"

        lines.append(
            f"\n• *{tname}*{is_current}\n"
            f"  {thread_label} | Model: `{model}`\n"
            f"  Path: `{wpath}`\n"
            f"  Conv: {conv_short}"
        )

    await update.message.reply_text("\n".join(lines), parse_mode=ParseMode.MARKDOWN)

async def status_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not _check_auth(update) or not update.message:
        return

    cpu_pct = psutil.cpu_percent(interval=0.5)
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage("/")

    active_tasks_count = sum(1 for t in agentapi.active_tasks.values() if not t.done())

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
