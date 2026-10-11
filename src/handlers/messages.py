from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any, Optional

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

from .. import config, db
from ..auth import check_auth
from ..intake import IngestedPrompt, MessageIntake
from ..presentation import (
    TelegramProgressSink,
    deliver_text,
    set_reaction,
)
from ..tasks import QueueItem, registry as task_registry
from ..turn_runner import TurnResult, TurnRunner, TurnSession

__all__ = [
    "get_intake",
    "intake",
    "message_router",
    "send_long_message",
]

_current_bot: Optional[Any] = None

send_long_message = deliver_text
_send_long_message = deliver_text


async def _process_agent_prompt(
    context: Any,
    chat_id: int,
    thread_id: int,
    topic: Optional[dict],
    prompt: str,
    status_msg_id: Optional[int] = None,
    user_message_id: Optional[int] = None,
) -> None:
    bot = context if hasattr(context, "send_message") else (getattr(context, "bot", None) or context)
    raw_ws = topic.get("workspace_path", "") if topic else ""
    workspace = raw_ws if (raw_ws and os.path.isdir(raw_ws)) else str(config.PROJECT_DIR)
    model = topic.get("model", config.DEFAULT_MODEL) if topic else config.DEFAULT_MODEL
    session = TurnSession(
        chat_id=chat_id,
        thread_id=thread_id,
        conversation_id=topic.get("conversation_id") if topic else None,
        workspace_path=workspace,
        model=model,
        topic_name=topic.get("topic_name") if topic else None,
    )
    sink = TelegramProgressSink(
        bot=bot,
        chat_id=chat_id,
        thread_id=thread_id,
        status_msg_id=status_msg_id,
        user_message_id=user_message_id,
        delivery_fn=_send_long_message,
    )
    try:
        result: TurnResult = await TurnRunner().run_turn(
            prompt=prompt, session=session, sink=sink, cwd=workspace, model=model
        )
        config.logger.info(
            "Turn completed for thread %d: conversation_id=%s, last_synced_step_index=%d, is_error=%s",
            thread_id,
            result.conversation_id,
            result.last_synced_step_index,
            result.is_error,
        )
        if result.is_error:
            await set_reaction(bot, chat_id, user_message_id, None)
    except (asyncio.CancelledError, Exception) as exc:
        is_cancel = isinstance(exc, asyncio.CancelledError)
        config.logger.info("Task for thread %d was cancelled.", thread_id) if is_cancel else config.logger.exception(
            "Error executing turn for thread %d: %s", thread_id, exc
        )
        await set_reaction(bot, chat_id, user_message_id, None)
    finally:
        await sink._safe_delete_status()


async def _on_ingested(prompt: IngestedPrompt) -> None:
    bot = getattr(prompt, "bot", None) or _current_bot
    chat_id, thread_id, status_msg_id = prompt.chat_id, prompt.thread_id, prompt.status_msg_id
    topic = await db.get_topic(chat_id, thread_id)
    if status_msg_id is None and bot:
        pos = task_registry.queue_size(thread_id)
        txt = (
            f"📥 Masuk antrean #{pos}. Tunggu sebentar ya, saya selesaikan tugas sebelumnya!"
            if pos > 0
            else ("⚙️ Menghubungkan ke agen..." if prompt.files else "🤔 Sebentar ...")
        )
        try:
            msg = await bot.send_message(
                chat_id=chat_id,
                message_thread_id=thread_id or None,
                text=txt,
                parse_mode=ParseMode.MARKDOWN,
            )
            status_msg_id = msg.message_id
        except Exception as e:
            config.logger.warning("Could not send initial queue status: %s", e)

    async def execute() -> None:
        await _process_agent_prompt(
            context=bot,
            chat_id=chat_id,
            thread_id=thread_id,
            topic=topic,
            prompt=prompt.prompt,
            status_msg_id=status_msg_id,
            user_message_id=prompt.user_message_id,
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
    await set_reaction(context.bot, chat_id, msg.message_id, "⚡")
    if not await db.get_topic(chat_id, thread_id):
        name = "General" if thread_id == 0 else f"Topic-{thread_id}"
        await db.save_topic(
            thread_id, chat_id, name, str(config.PROJECT_DIR), None, config.DEFAULT_MODEL, 0
        )
        config.logger.info("Auto-registered topic %d for project %s", thread_id, config.PROJECT_DIR.name)
    global _current_bot
    _current_bot = context.bot
    await get_intake().handle_message(msg, context.bot)
