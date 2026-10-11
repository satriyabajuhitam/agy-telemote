import asyncio
import inspect
import os
from datetime import timedelta
from pathlib import Path
from typing import Any, Optional

from telegram import ReactionTypeEmoji, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, RetryAfter
from telegram.ext import ContextTypes

from .. import config, db
from ..auth import check_auth
from ..formatting import deliver_markdown_message
from ..intake import IngestedPrompt, MessageIntake
from ..presentation import TelegramProgressSink
from ..tasks import QueueItem, registry as task_registry
from ..turn_runner import TurnResult, TurnRunner, TurnSession

_current_bot: Optional[Any] = None


def get_retry_delay(exc: RetryAfter) -> float:
    ra = getattr(exc, "retry_after", 1.0)
    return ra.total_seconds() if isinstance(ra, timedelta) else (float(ra) if str(ra).replace(".", "", 1).isdigit() else 1.0)


async def _set_reaction(bot: Any, chat_id: int, message_id: Optional[int], emoji: Optional[str] = "⚡") -> None:
    if not bot or not message_id or not chat_id:
        return
    reaction = [ReactionTypeEmoji(emoji=emoji)] if emoji else []
    try:
        fn = getattr(bot, "set_message_reaction", None)
        if not fn and hasattr(bot, "bot"):
            fn = getattr(bot.bot, "set_message_reaction", None)
        if callable(fn):
            res = fn(chat_id=chat_id, message_id=message_id, reaction=reaction)
            if inspect.isawaitable(res):
                await res
    except Exception as e:
        config.logger.debug("Gagal menyetel reaksi Telegram: %s", e)


async def _safe_bot_edit_message_text(bot: Any, chat_id: int, message_id: int, text: str, reply_markup: Any = None) -> None:
    for mode in (ParseMode.MARKDOWN, None):
        try:
            clean = text if mode else text.replace("*", "").replace("_", "").replace("`", "")
            await bot.edit_message_text(chat_id=chat_id, message_id=message_id, text=clean, reply_markup=reply_markup, parse_mode=mode)
            return
        except RetryAfter as e:
            delay = get_retry_delay(e)
            config.logger.warning("Telegram Flood Control: sleep %.1fs", delay)
            await asyncio.sleep(delay)
        except BadRequest as e:
            if "message is not modified" in str(e).lower():
                return
        except Exception:
            break


send_long_message = deliver_markdown_message
_send_long_message = deliver_markdown_message


async def _process_agent_prompt(
    context: Any, chat_id: int, thread_id: int, topic: Optional[dict], prompt: str,
    status_msg_id: Optional[int] = None, user_message_id: Optional[int] = None,
) -> None:
    bot = context if hasattr(context, "send_message") else (getattr(context, "bot", None) or context)
    raw_ws = topic.get("workspace_path", "") if topic else ""
    workspace = raw_ws if (raw_ws and os.path.isdir(raw_ws)) else str(config.PROJECT_DIR)
    model = topic.get("model", config.DEFAULT_MODEL) if topic else config.DEFAULT_MODEL
    session = TurnSession(
        chat_id=chat_id, thread_id=thread_id, conversation_id=topic.get("conversation_id") if topic else None,
        workspace_path=workspace, model=model, topic_name=topic.get("topic_name") if topic else None,
    )
    sink = TelegramProgressSink(
        bot=bot, chat_id=chat_id, thread_id=thread_id, status_msg_id=status_msg_id,
        user_message_id=user_message_id, delivery_fn=_send_long_message,
    )
    try:
        result: TurnResult = await TurnRunner().run_turn(prompt=prompt, session=session, sink=sink, cwd=workspace, model=model)
        config.logger.info(
            "Turn completed for thread %d: conversation_id=%s, last_synced_step_index=%d, is_error=%s",
            thread_id, result.conversation_id, result.last_synced_step_index, result.is_error,
        )
        if result.is_error:
            await _set_reaction(bot, chat_id, user_message_id, None)
    except (asyncio.CancelledError, Exception) as exc:
        is_cancel = isinstance(exc, asyncio.CancelledError)
        config.logger.info("Task for thread %d was cancelled.", thread_id) if is_cancel else config.logger.exception("Error executing turn for thread %d: %s", thread_id, exc)
        await _set_reaction(bot, chat_id, user_message_id, None)
    finally:
        await sink._safe_delete_status()


async def _on_ingested(prompt: IngestedPrompt) -> None:
    bot = getattr(prompt, "bot", None) or _current_bot
    chat_id, thread_id, status_msg_id = prompt.chat_id, prompt.thread_id, prompt.status_msg_id
    topic = await db.get_topic(chat_id, thread_id)
    if status_msg_id is None and bot:
        pos = task_registry.queue_size(thread_id)
        txt = (
            f"📥 Masuk antrean #{pos}. Tunggu sebentar ya, saya selesaikan tugas sebelumnya!" if pos > 0
            else ("⚙️ Menghubungkan ke agen..." if prompt.files else "🤔 Sebentar ...")
        )
        try:
            msg = await bot.send_message(chat_id=chat_id, message_thread_id=thread_id or None, text=txt, parse_mode=ParseMode.MARKDOWN)
            status_msg_id = msg.message_id
        except Exception as e:
            config.logger.warning("Could not send initial queue status: %s", e)

    async def execute() -> None:
        await _process_agent_prompt(
            context=bot, chat_id=chat_id, thread_id=thread_id, topic=topic, prompt=prompt.prompt,
            status_msg_id=status_msg_id, user_message_id=prompt.user_message_id,
        )

    await task_registry.enqueue(thread_id, QueueItem(prompt=prompt.prompt, execute_fn=execute))


intake: MessageIntake = MessageIntake(uploads_dir=config.UPLOADS_DIR, on_ingested=_on_ingested)


def get_intake() -> MessageIntake:
    target_dir = Path(config.UPLOADS_DIR).resolve()
    if intake.uploads_dir != target_dir:
        intake.uploads_dir = target_dir
    return intake


async def message_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return
    msg = update.message
    if msg.forum_topic_created or msg.forum_topic_edited or msg.forum_topic_closed:
        return
    chat_id, thread_id = update.effective_chat.id, msg.message_thread_id or 0
    msg.chat_id, msg.chat = chat_id, update.effective_chat
    await _set_reaction(context.bot, chat_id, msg.message_id, "⚡")
    if not await db.get_topic(chat_id, thread_id):
        name = "General" if thread_id == 0 else f"Thread-{thread_id}"
        await db.save_topic(thread_id, chat_id, name, str(config.PROJECT_DIR), None, config.DEFAULT_MODEL, 0)
        config.logger.info("Auto-registered thread %d for project %s", thread_id, config.PROJECT_DIR.name)
    global _current_bot
    _current_bot = context.bot
    await get_intake().handle_message(msg, context.bot)
