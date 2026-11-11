import sys
from pathlib import Path
from typing import Any, Callable, Optional, Sequence
import httpx
import psutil  # type: ignore[import-untyped]
from telegram import BotCommand, Update
from telegram.error import NetworkError, TelegramError, TimedOut
from telegram.request import HTTPXRequest
from telegram.ext import (
    Application,
    ApplicationBuilder,
    BaseHandler,
    CommandHandler as ExtCommandHandler,
    CallbackQueryHandler,
    ContextTypes,
    MessageHandler,
    filters as ext_filters,
)

from . import config
from . import db
from .handlers import commands
from .handlers import messages
from .handlers import topics
from .handlers.messages import intake
from .tasks import topic_queue

filters = ext_filters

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

    config.logger.info("Synchronizing topics Target Project to %s...", config.PROJECT_DIR)
    await db.sync_all_topics_workspace(str(config.PROJECT_DIR))
    config.logger.info("Topics Target Project synchronized successfully.")

    try:
        psutil.cpu_percent(interval=None)
        config.logger.info("Calibrated psutil CPU percent initial reading.")
    except Exception as e:
        config.logger.warning("Failed to calibrate psutil CPU percent: %s", e)

    try:
        me = await application.bot.get_me()
        has_topics = getattr(me, "has_topics_enabled", False)
        allows_user_topics = getattr(me, "allows_users_to_create_topics", False)
        if has_topics:
            config.logger.info(
                "Telegram Threaded Mode is ACTIVE (allows_user_topics=%s): Forum topics enabled in 1-on-1 DMs.",
                allows_user_topics,
            )
        else:
            config.logger.info(
                "Telegram Threaded Mode is DISABLED: 1-on-1 DMs will operate as single continuous sessions."
            )
        try:
            setattr(application.bot, "has_topics_enabled", bool(has_topics))
            setattr(application.bot, "allows_users_to_create_topics", bool(allows_user_topics))
        except (AttributeError, TypeError):
            try:
                object.__setattr__(application.bot, "has_topics_enabled", bool(has_topics))
                object.__setattr__(application.bot, "allows_users_to_create_topics", bool(allows_user_topics))
            except (AttributeError, TypeError):
                setattr(type(application.bot), "has_topics_enabled", bool(has_topics))
                setattr(type(application.bot), "allows_users_to_create_topics", bool(allows_user_topics))
        if hasattr(application, "bot_data") and isinstance(application.bot_data, dict):
            application.bot_data["has_topics_enabled"] = bool(has_topics)
            application.bot_data["allows_users_to_create_topics"] = bool(allows_user_topics)
    except Exception as e:
        config.logger.warning("Failed to introspect bot capabilities during post_init: %s", e)

    config.logger.info("Registering bot commands menu to Telegram...")
    lock_single_project = bool(getattr(config, "LOCK_SINGLE_PROJECT", False))
    commands_list = [
        BotCommand("start", "Introduction & assistant capability summary"),
        BotCommand("help", "Operational guide and command reference"),
        BotCommand("new", "Start a new Topic Session for this Target Project"),
    ]
    if not lock_single_project:
        commands_list.append(BotCommand("bind", "Bind this topic to a target project workspace"))
    commands_list.extend([
        BotCommand("model", "Select AI model (Gemini / Claude / GPT-OSS)"),
        BotCommand("effort", "Configure AI reasoning effort (low, medium, high)"),
        BotCommand("clear", "Reset active Session trajectory in this topic"),
        BotCommand("stop", "Cancel active Turn or drain Topic Queue"),
        BotCommand("status", "Check system resources, active Session, and Topic Queue"),
        BotCommand("delete", "Delete this topic and permanently purge Session memory"),
        BotCommand("title", "Rename current forum topic and sync session title"),

        BotCommand("goal", "Autonomous focus mode to achieve target"),
        BotCommand("schedule", "Schedule reminders or recurring cron jobs"),
        BotCommand("plan", "Plan implementation strategy before coding"),
        BotCommand("browser", "Research and retrieve web pages via agent"),
        BotCommand("boost", "Deep reasoning and multi-perspective verification"),
        BotCommand("grill_me", "Interactive interview to refine requirements"),
        BotCommand("teamwork", "Execute task with parallel subagents"),
        BotCommand("learn", "Persist project-specific conventions"),
    ])
    try:
        await application.bot.set_my_commands(commands_list)
        config.logger.info("Bot commands successfully registered.")
    except (TelegramError, TimedOut) as e:
        config.logger.error("Failed to register bot commands: %s", e)
    except Exception as e:
        config.logger.error("Failed to register bot commands: %s", e)

async def on_shutdown(app: Application) -> None:
    config.logger.info("Shutting down... cancelling active Turns.")
    await topic_queue.cancel_all()
    await intake.shutdown(timeout=2.0)


async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    if isinstance(context.error, (NetworkError, TimedOut)):
        config.logger.warning("Telegram network error while handling update: %s", context.error)
        if isinstance(update, Update) and update.effective_message:
            try:
                await update.effective_message.reply_text(
                    "⚠️ Telegram network issue. Please retry sending your message."
                )
            except Exception:
                pass
        return

    config.logger.error("Exception while handling an update:", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text(
                "⚠️ Internal system error (Uncaught Exception)."
            )
        except Exception:
            pass


class DirectiveCommandHandler(ExtCommandHandler):
    """CommandHandler supporting hyphenated command aliases, bot mentions, and whitespace.

    python-telegram-bot's default CommandHandler strictly validates commands against
    ^[\\da-z_]{1,32}$, rejecting hyphenated aliases that Telegram clients still deliver.
    """

    def __init__(
        self,
        command: str | Sequence[str] | set[str] | frozenset[str],
        callback: Callable[..., Any],
        filters: Optional[ext_filters.BaseFilter] = None,
        block: bool = True,
        has_args: Optional[bool | int] = None,
    ) -> None:
        BaseHandler.__init__(self, callback, block=block)
        if isinstance(command, str):
            commands = frozenset({command.lower()})
        else:
            commands = frozenset(x.lower() for x in command)
        self.commands: frozenset[str] = commands
        self.filters: ext_filters.BaseFilter = (
            filters if filters is not None else ext_filters.UpdateType.MESSAGES
        )
        self.has_args: Optional[bool | int] = has_args
        if isinstance(self.has_args, int) and self.has_args < 0:
            raise ValueError("CommandHandler argument has_args cannot be a negative integer")

    def check_update(
        self, update: object
    ) -> bool | tuple[list[str], bool | Optional[dict[str, Any]]] | None:
        if isinstance(update, Update) and update.effective_message:
            message = update.effective_message
            if message.text:
                stripped = message.text.strip()
                if stripped.startswith("/"):
                    parts = stripped.split()
                    if not parts:
                        return None
                    token = parts[0][1:]
                    bot = None
                    try:
                        bot = message.get_bot()
                    except Exception:
                        bot = None
                    if not bot and hasattr(update, "get_bot"):
                        try:
                            bot = update.get_bot()
                        except Exception:
                            bot = None
                    bot_user = getattr(bot, "username", None) if bot else None
                    cmd_parts = token.split("@")
                    if len(cmd_parts) > 2:
                        return None
                    if len(cmd_parts) == 2:
                        target_bot = cmd_parts[1].strip()
                        if not target_bot:
                            return None
                        if bot_user and target_bot.lower() != bot_user.lower():
                            return None
                    cmd_name = cmd_parts[0].lower()
                    if cmd_name in self.commands:
                        args = parts[1:]
                        if not self._check_correct_args(args):
                            return None
                        filter_result = self.filters.check_update(update)
                        if filter_result:
                            return args, filter_result
                        return False
        return None


class CommandHandler(DirectiveCommandHandler):
    """Resilient CommandHandler supporting leading/trailing whitespace, bot mentions, and standard commands."""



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
    app.add_handler(CommandHandler("plan", commands.directive_handler))
    app.add_handler(CommandHandler("boost", commands.directive_handler))
    app.add_handler(CommandHandler("goal", commands.directive_handler))
    app.add_handler(CommandHandler("grill_me", commands.directive_handler))
    app.add_handler(DirectiveCommandHandler("grill-me", commands.directive_handler))
    app.add_handler(CommandHandler("teamwork", commands.directive_handler))
    app.add_handler(DirectiveCommandHandler("teamwork-preview", commands.directive_handler))
    app.add_handler(CommandHandler("learn", commands.directive_handler))
    app.add_handler(CommandHandler("title", commands.title_handler))
    app.add_handler(CommandHandler("tittle", commands.title_handler))
    app.add_handler(CommandHandler("rename", commands.title_handler))
    app.add_handler(CommandHandler("effort", commands.effort_handler))
    app.add_handler(CommandHandler("quota", commands.quota_handler))
    app.add_handler(CommandHandler("switch", commands.switch_handler))

    # Native Telegram Topic Event Handlers
    app.add_handler(MessageHandler(filters.StatusUpdate.FORUM_TOPIC_CREATED, topics.topic_created_handler))
    app.add_handler(MessageHandler(filters.StatusUpdate.FORUM_TOPIC_EDITED, topics.topic_edited_handler))
    app.add_handler(MessageHandler(filters.StatusUpdate.FORUM_TOPIC_CLOSED, topics.topic_closed_handler))

    # Callback Query Handlers
    app.add_handler(CallbackQueryHandler(commands.model_callback_handler, pattern=r"^model_select:"))
    app.add_handler(
        CallbackQueryHandler(
            commands.bind_callback_handler, pattern=r"^bind_(confirm|cancel):"
        )
    )
    app.add_handler(
        CallbackQueryHandler(
            commands.delete_callback_handler, pattern=r"^delete_(confirm|cancel):"
        )
    )
    app.add_handler(
        CallbackQueryHandler(
            commands.effort_callback_handler, pattern=r"^effort_set:"
        )
    )
    app.add_handler(
        CallbackQueryHandler(
            commands.switch_callback_handler, pattern=r"^switch_account:"
        )
    )

    # Fallback Message Router (Text, Voice, Photos, Documents)
    app.add_handler(
        MessageHandler(
            (filters.TEXT | filters.VOICE | filters.PHOTO | filters.Document.ALL)
            & ~filters.StatusUpdate.ALL,
            messages.message_router,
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
