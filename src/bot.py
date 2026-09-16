import sys
import asyncio
from telegram import BotCommand, Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    CallbackQueryHandler,
    MessageHandler,
    filters
)

from . import config
from . import db
from .handlers import commands
from .handlers import messages
from .handlers import topics
from .tasks import registry as task_registry

async def post_init(application) -> None:
    config.logger.info("Initializing SQLite database at %s", config.DB_PATH)
    await db.init_db()
    config.logger.info("Database initialized successfully.")

    # Start background remote trajectory synchronization poller
    sync_task = asyncio.create_task(topics.start_remote_sync_poller(application.bot))
    application.bot_data["sync_task"] = sync_task

    config.logger.info("Registering bot commands menu to Telegram...")
    commands_list = [
        BotCommand("start", "Tampilkan overview bot dan ringkasan fitur"),
        BotCommand("help", "Panduan gestur dan penggunaan bot"),
        BotCommand("create", "Buat folder project baru di VPS & buka topic"),
        BotCommand("new", "Buat sesi thread baru (ikut project aktif / conversations)"),
        BotCommand("bind", "Hubungkan topic dengan folder workspace yang ada"),
        BotCommand("delete", "Hapus thread topic & hancurkan memori sesi"),
        BotCommand("model", "Ganti tier model AI (flash_lite, flash, pro)"),
        BotCommand("clear", "Reset riwayat percakapan di topic ini"),
        BotCommand("stop", "Batalkan secara paksa eksekusi agen yang berjalan"),
        BotCommand("list", "Tampilkan daftar workspace/topic aktif"),
        BotCommand("status", "Monitor beban CPU, RAM, & antrean proses"),
        
        BotCommand("goal", "Bekerja mandiri tanpa henti sampai target tercapai"),
        BotCommand("schedule", "Jadwalkan pekerjaan background/buat pengingat"),
        BotCommand("plan", "Riset & buat proposal Markdown sebelum koding"),
        BotCommand("browser", "Gunakan agen untuk riset & baca web"),
        BotCommand("boost", "Penalaran ketat & simulasi untuk bug sulit"),
        BotCommand("grill_me", "Wawancara saya satu per satu mematangkan ide"),
        BotCommand("teamwork", "Panggil banyak subagent paralel"),
        BotCommand("learn", "Pelajari dan ingat pola koding proyek ini"),
    ]
    try:
        await application.bot.set_my_commands(commands_list)
        config.logger.info("Bot commands successfully registered.")
    except Exception as e:
        config.logger.error("Gagal mendaftarkan bot commands: %s", e)

def main() -> None:
    if not config.TELEGRAM_BOT_TOKEN:
        config.logger.error("TELEGRAM_BOT_TOKEN belum diset di .env!")
        print("ERROR: Harap isi TELEGRAM_BOT_TOKEN dan TELEGRAM_ALLOWED_USERS di file .env di root direktori project")
        sys.exit(1)

    config.logger.info("Starting Antigravity Telegram Gateway...")
    config.logger.info("Allowed users: %s", config.TELEGRAM_ALLOWED_USERS)
    config.logger.info("Default model: %s", config.DEFAULT_MODEL)

    async def on_shutdown(app) -> None:
        config.logger.info('Shutting down... cancelling active agent tasks.')
        task_registry.cancel_all()
        sync_task = app.bot_data.get("sync_task")
        if sync_task:
            sync_task.cancel()
            try:
                await sync_task
            except asyncio.CancelledError:
                pass

    async def error_handler(update: object, context) -> None:
        config.logger.error("Exception while handling an update:", exc_info=context.error)
        if isinstance(update, Update) and update.effective_message:
            try:
                await update.effective_message.reply_text(
                    "⚠️ Maaf, terjadi kesalahan internal pada sistem (Uncaught Exception)."
                )
            except Exception:
                pass

    app = (
        ApplicationBuilder()
        .token(config.TELEGRAM_BOT_TOKEN)
        .post_init(post_init)
        .post_shutdown(on_shutdown)
        .build()
    )

    app.add_error_handler(error_handler)

    # Command Handlers
    app.add_handler(CommandHandler("start", commands.start_handler))
    app.add_handler(CommandHandler("help", commands.help_handler))
    app.add_handler(CommandHandler("create", commands.create_handler))
    app.add_handler(CommandHandler("new", commands.new_handler))
    app.add_handler(CommandHandler("model", commands.model_handler))
    app.add_handler(CommandHandler("bind", commands.bind_handler))
    app.add_handler(CommandHandler("stop", commands.stop_handler))
    app.add_handler(CommandHandler("clear", commands.clear_handler))
    app.add_handler(CommandHandler("delete", commands.delete_handler))
    app.add_handler(CommandHandler("list", commands.list_handler))
    app.add_handler(CommandHandler("status", commands.status_handler))

    # Native Telegram Topic Event Handlers
    app.add_handler(MessageHandler(filters.StatusUpdate.FORUM_TOPIC_CREATED, topics.topic_created_handler))
    app.add_handler(MessageHandler(filters.StatusUpdate.FORUM_TOPIC_EDITED, topics.topic_edited_handler))
    app.add_handler(MessageHandler(filters.StatusUpdate.FORUM_TOPIC_CLOSED, topics.topic_closed_handler))

    # Callback Query Handlers
    app.add_handler(CallbackQueryHandler(commands.model_callback_handler, pattern=r"^model_select:"))
    app.add_handler(CallbackQueryHandler(topics.topic_bind_callback_handler, pattern=r"^bind_thread_ws:"))
    app.add_handler(CallbackQueryHandler(messages.interaction_callback_handler, pattern=r"^(q:|appr:|plan_appr:)"))

    # Message Router (Text, Voice, Photos, Documents) - Excludes commands and status updates
    app.add_handler(
        MessageHandler(
            (filters.TEXT | filters.VOICE | filters.PHOTO | filters.Document.ALL)
            & ~filters.StatusUpdate.ALL,
            messages.message_router
        )
    )

    app.run_polling()

if __name__ == "__main__":
    main()
