import sys
import asyncio
from pathlib import Path
from typing import Optional
import httpx
import psutil
from telegram import BotCommand, Update
from telegram.error import NetworkError, TimedOut
from telegram.request import HTTPXRequest
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
    MessageHandler,
    filters
)

from . import config
from . import db
from .handlers import commands
from .handlers import messages
from .handlers import topics
from .tasks import registry as task_registry

async def post_init(application: Application) -> None:
    config.logger.info("Initializing SQLite database at %s", config.DB_PATH)
    await db.init_db()
    config.logger.info("Database initialized successfully.")

    try:
        proj_dir = Path(config.PROJECT_DIR) if isinstance(config.PROJECT_DIR, str) else config.PROJECT_DIR
        proj_dir.mkdir(parents=True, exist_ok=True)
        config.logger.info("Project directory verified/created: %s", config.PROJECT_DIR)
    except OSError as e:
        config.logger.error("Failed to create project directory %s: %s", config.PROJECT_DIR, e)

    config.logger.info("Synchronizing topics workspace to %s...", config.PROJECT_DIR)
    await db.sync_all_topics_workspace(str(config.PROJECT_DIR))
    config.logger.info("Topics workspace synchronized successfully.")

    try:
        psutil.cpu_percent(interval=None)
        config.logger.info("Calibrated psutil CPU percent initial reading.")
    except Exception as e:
        config.logger.warning("Failed to calibrate psutil CPU percent: %s", e)

    config.logger.info("Registering bot commands menu to Telegram...")
    commands_list = [
        BotCommand("start", "Kenalan & ringkasan kemampuan asisten"),
        BotCommand("help", "Panduan praktis cara pakai bot"),
        BotCommand("new", "Buka sesi topik baru untuk workspace ini"),
        BotCommand("model", "Pilih model AI (Flash Lite / Flash / Pro)"),
        BotCommand("clear", "Bersihkan memori obrolan di topik ini"),
        BotCommand("stop", "Hentikan tugas yang lagi berjalan"),
        BotCommand("status", "Cek kondisi server, RAM, & antrean"),

        BotCommand("goal", "Mode fokus mandiri sampai target beres"),
        BotCommand("schedule", "Pasang reminder atau cron job otomatis"),
        BotCommand("plan", "Bikin rencana pengerjaan dulu sebelum koding"),
        BotCommand("browser", "Riset & baca halaman web via asisten"),
        BotCommand("boost", "Deep thinking & analisa mendalam untuk bug sulit"),
        BotCommand("grill_me", "Wawancara interaktif untuk mematangkan ide"),
        BotCommand("teamwork", "Keroyok tugas bareng tim subagent"),
        BotCommand("learn", "Pelajari & simpan kebiasaan koding di workspace ini"),
    ]
    try:
        await application.bot.set_my_commands(commands_list)
        config.logger.info("Bot commands successfully registered.")
    except Exception as e:
        config.logger.error("Gagal mendaftarkan bot commands: %s", e)

async def on_shutdown(app: Application) -> None:
    config.logger.info("Shutting down... cancelling active agent tasks.")
    task_registry.cancel_all()
    cancelled = messages.cancel_media_groups()
    if isinstance(cancelled, list) and cancelled:
        await asyncio.gather(*cancelled, return_exceptions=True)


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    if isinstance(context.error, (NetworkError, TimedOut)):
        config.logger.warning("Telegram network error while handling update: %s", context.error)
        if isinstance(update, Update) and update.effective_message:
            try:
                await update.effective_message.reply_text(
                    "⚠️ Koneksi ke server Telegram sedang mengalami gangguan jaringan. Silakan coba kirim ulang pesan Anda."
                )
            except Exception:
                pass
        return

    config.logger.error("Exception while handling an update:", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text(
                "⚠️ Maaf, terjadi kesalahan internal pada sistem (Uncaught Exception)."
            )
        except Exception:
            pass

def build_application(token: Optional[str] = None) -> Application:
    bot_token = token or config.TELEGRAM_BOT_TOKEN or "123456:dummytoken"

    # Configure robust HTTP transport with retries and resilient timeouts
    # to absorb network jitter and packet loss to Telegram API servers
    transport = httpx.AsyncHTTPTransport(retries=3)
    request = HTTPXRequest(
        connect_timeout=20.0,
        read_timeout=20.0,
        write_timeout=20.0,
        pool_timeout=5.0,
        connection_pool_size=256,
        httpx_kwargs={"transport": transport},
    )
    get_updates_request = HTTPXRequest(
        connect_timeout=20.0,
        read_timeout=30.0,
        write_timeout=20.0,
        pool_timeout=5.0,
        connection_pool_size=4,
        httpx_kwargs={"transport": transport},
    )

    app = (
        ApplicationBuilder()
        .token(bot_token)
        .request(request)
        .get_updates_request(get_updates_request)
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

    # Message Router (Text, Voice, Photos, Documents) - Excludes commands and status updates
    app.add_handler(
        MessageHandler(
            (filters.TEXT | filters.VOICE | filters.PHOTO | filters.Document.ALL)
            & ~filters.StatusUpdate.ALL,
            messages.message_router
        )
    )

    return app

def main() -> None:
    if not config.TELEGRAM_BOT_TOKEN:
        config.logger.error("TELEGRAM_BOT_TOKEN belum diset di .env!")
        print("ERROR: Harap isi TELEGRAM_BOT_TOKEN dan TELEGRAM_ALLOWED_USERS di file .env di root direktori project")
        sys.exit(1)

    config.logger.info("Starting Antigravity Telemote...")
    config.logger.info("Allowed users: %s", config.TELEGRAM_ALLOWED_USERS)
    config.logger.info("Default model: %s", config.DEFAULT_MODEL)

    app = build_application(config.TELEGRAM_BOT_TOKEN)
    app.run_polling()

if __name__ == "__main__":
    main()
