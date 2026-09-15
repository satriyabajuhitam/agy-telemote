import os
import asyncio
from pathlib import Path
from typing import Optional
from telegram import Update
from telegram.constants import ChatAction, ParseMode
from telegram.ext import ContextTypes

from .. import config
from .. import db
from .. import agentapi
from .. import stt
from ..auth import check_auth
from ..formatting import markdown_to_telegram_html
from ..tasks import registry as task_registry

async def _send_long_message(context: ContextTypes.DEFAULT_TYPE, chat_id: int, thread_id: Optional[int], text: str) -> None:
    """Splits and sends long messages within Telegram's 4096 character limit using HTML formatting."""
    send_thread_id = thread_id if thread_id and thread_id > 0 else None
    
    # 2.5 Fix: Splitting text logically before converting to HTML to avoid breaking tags
    chunk_size = 3500
    paragraphs = text.split('\n\n')
    
    chunks = []
    current_chunk = ""
    
    for p in paragraphs:
        if len(current_chunk) + len(p) + 2 > chunk_size:
            if current_chunk:
                chunks.append(current_chunk)
            # If a single paragraph is too huge, hard split it
            if len(p) > chunk_size:
                for i in range(0, len(p), chunk_size):
                    chunks.append(p[i:i+chunk_size])
                current_chunk = ""
            else:
                current_chunk = p
        else:
            if current_chunk:
                current_chunk += "\n\n" + p
            else:
                current_chunk = p
                
    if current_chunk:
        chunks.append(current_chunk)
        
    for chunk in chunks:
        formatted_html = markdown_to_telegram_html(chunk)
        try:
            await context.bot.send_message(
                chat_id=chat_id,
                message_thread_id=send_thread_id,
                text=formatted_html,
                parse_mode=ParseMode.HTML
            )
        except Exception as e:
            config.logger.warning("HTML send failed (%s), falling back to plain text", e)
            await context.bot.send_message(
                chat_id=chat_id,
                message_thread_id=send_thread_id,
                text=chunk
            )
            
async def _process_agent_prompt(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    thread_id: int,
    topic: dict,
    prompt: str
) -> None:
    raw_ws = topic.get("workspace_path", "")
    workspace = raw_ws if (raw_ws and os.path.isdir(raw_ws)) else None
    model = topic.get("model", config.DEFAULT_MODEL)
    conv_id = topic.get("conversation_id")
    send_thread_id = thread_id if thread_id > 0 else None

    async def heartbeat_typing():
        try:
            await context.bot.send_chat_action(
                chat_id=chat_id,
                message_thread_id=send_thread_id,
                action=ChatAction.TYPING
            )
        except Exception as e:
            config.logger.debug("Heartbeat error: %s", e)

    # Initial typing heartbeat
    await heartbeat_typing()

    try:
        if not conv_id:
            config.logger.info("Initializing new conversation for thread %d in %s", thread_id, workspace or "outside-of-project")
            conv_id = await agentapi.new_conversation(prompt=prompt, model=model, cwd=workspace)
            await db.update_conversation_id(thread_id, conv_id)
            start_line = 0
        else:
            start_line = agentapi.get_transcript_line_count(conv_id)
            config.logger.info("Sending message to existing conversation %s (from line %d, cwd=%s)", conv_id, start_line, workspace or "outside-of-project")
            await agentapi.send_message(conv_id, prompt, cwd=workspace)

        response_text = await agentapi.wait_for_response(
            conversation_id=conv_id,
            start_line_idx=start_line,
            on_heartbeat=heartbeat_typing,
            timeout=600.0
        )

        if response_text:
            await _send_long_message(context, chat_id, thread_id, response_text)
        else:
            await context.bot.send_message(
                chat_id=chat_id,
                message_thread_id=send_thread_id,
                text="ℹ️ Selesai tanpa teks balasan."
            )

    except asyncio.CancelledError:
        config.logger.info("Task for thread %d was cancelled.", thread_id)
    except asyncio.TimeoutError:
        config.logger.warning("Timeout waiting for agent in thread %d", thread_id)
        await context.bot.send_message(
            chat_id=chat_id,
            message_thread_id=send_thread_id,
            text="⏱️ _Waktu tunggu habis (timeout 10 menit). Agent sedang sibuk atau operasi memakan waktu lama._",
            parse_mode=ParseMode.MARKDOWN
        )
    except Exception as e:
        config.logger.error("Error processing agent execution: %s", e, exc_info=True)
        await context.bot.send_message(
            chat_id=chat_id,
            message_thread_id=send_thread_id,
            text=f"❌ *Error eksekusi agent*:\n`{e}`",
            parse_mode=ParseMode.MARKDOWN
        )

async def message_router(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    # Ignore Telegram forum topic status events
    if (
        update.message.forum_topic_created
        or update.message.forum_topic_edited
        or update.message.forum_topic_closed
    ):
        return

    chat_id = update.effective_chat.id
    raw_thread_id = update.message.message_thread_id
    effective_thread_id = raw_thread_id if raw_thread_id is not None else 0

    topic = await db.get_topic(chat_id, effective_thread_id)

    # Race condition grace check: If newly created thread, give callback query a moment
    if not topic and effective_thread_id > 0:
        await asyncio.sleep(0.6)
        topic = await db.get_topic(chat_id, effective_thread_id)

    if not topic:
        default_name = "General" if effective_thread_id == 0 else f"Thread-{effective_thread_id}"
        await db.save_topic(
            thread_id=effective_thread_id,
            chat_id=chat_id,
            topic_name=default_name,
            workspace_path="",
            conversation_id=None,
            model=config.DEFAULT_MODEL
        )
        topic = await db.get_topic(chat_id, effective_thread_id)
        config.logger.info("Auto-registered thread %d with default No-Project", effective_thread_id)

    prompt = ""

    # 1. Voice Note STT
    if update.message.voice:
        try:
            status_msg = await update.message.reply_text(
                "🎙️ _Mentranskripsikan suara..._",
                parse_mode=ParseMode.MARKDOWN
            )
            file = await context.bot.get_file(update.message.voice.file_id)

            scratch_dir = config.BASE_DIR / "scratch"
            os.makedirs(scratch_dir, exist_ok=True)
            voice_path = scratch_dir / f"voice_{update.message.voice.file_id}.oga"

            await file.download_to_drive(custom_path=voice_path)
            prompt = await stt.transcribe_audio(voice_path)

            if voice_path.exists():
                voice_path.unlink()

            await status_msg.edit_text(f"🎤 *Transkripsi*: \"_{prompt}_\"", parse_mode=ParseMode.MARKDOWN)
        except Exception as e:
            config.logger.error("Failed to transcribe voice: %s", e)
            await update.message.reply_text(f"❌ Gagal mentranskripsikan audio: `{e}`")
            return

    # 2. Text Message
    elif update.message.text:
        prompt = update.message.text.strip()

    # 3. Document or Photo
    elif update.message.document or update.message.photo:
        base_ws = topic.get("workspace_path", "")
        base_dir = Path(base_ws) if (base_ws and os.path.isdir(base_ws)) else config.USER_HOME_DIR
        uploads_dir = base_dir / "uploads"
        os.makedirs(uploads_dir, exist_ok=True)

        caption = update.message.caption or ""
        if update.message.document:
            doc = update.message.document
            file = await context.bot.get_file(doc.file_id)
            target_path = uploads_dir / doc.file_name
            await file.download_to_drive(custom_path=target_path)
            prompt = f"User uploaded document to '{target_path}'. Caption: {caption}".strip()
        else:
            photo = update.message.photo[-1]
            file = await context.bot.get_file(photo.file_id)
            target_path = uploads_dir / f"photo_{photo.file_id}.jpg"
            await file.download_to_drive(custom_path=target_path)
            prompt = f"User uploaded photo to '{target_path}'. Caption: {caption}".strip()

    if not prompt:
        return

    # Translate specific bot menu slash commands to Antigravity IDE format
    if prompt.startswith("/grill_me"):
        prompt = "/grill-me" + prompt[9:]
    elif prompt.startswith("/teamwork"):
        prompt = "/teamwork-preview" + prompt[9:]

    # Enqueue for sequential processing
    from ..tasks import QueueItem

    send_thread_id = effective_thread_id if effective_thread_id > 0 else None
    
    position = task_registry.queue_size(effective_thread_id)
    status_text = "⏳ Agent sedang menyiapkan memori..."
    if position > 0:
        status_text = f"📥 Pesan diterima. Antrean: *{position}* pesan sebelumnya sedang diproses."
        
    status_msg = await context.bot.send_message(
        chat_id=chat_id,
        message_thread_id=send_thread_id,
        text=status_text,
        parse_mode=ParseMode.MARKDOWN
    )

    async def execute():
        await _process_agent_prompt(context, chat_id, effective_thread_id, topic, prompt, status_msg.message_id)

    item = QueueItem(prompt=prompt, execute_fn=execute)
    await task_registry.enqueue(effective_thread_id, item)
