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

def _check_auth(update: Update) -> bool:
    user = update.effective_user
    if not user or not config.is_user_allowed(user.id):
        return False
    return True

async def _send_long_message(context: ContextTypes.DEFAULT_TYPE, chat_id: int, thread_id: Optional[int], text: str) -> None:
    """Splits and sends long messages within Telegram's 4096 character limit."""
    send_thread_id = thread_id if thread_id and thread_id > 0 else None
    chunk_size = 4000
    for i in range(0, len(text), chunk_size):
        chunk = text[i:i + chunk_size]
        try:
            await context.bot.send_message(
                chat_id=chat_id,
                message_thread_id=send_thread_id,
                text=chunk,
                parse_mode=ParseMode.MARKDOWN
            )
        except Exception:
            # Fallback to plain text if Markdown format is malformed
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
    workspace = topic["workspace_path"]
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
            config.logger.info("Initializing new conversation for thread %d in %s", thread_id, workspace)
            conv_id = await agentapi.new_conversation(prompt=prompt, model=model, cwd=workspace)
            await db.update_conversation_id(thread_id, conv_id)
            start_line = 0
        else:
            start_line = agentapi.get_transcript_line_count(conv_id)
            config.logger.info("Sending message to existing conversation %s (from line %d)", conv_id, start_line)
            await agentapi.send_message(conv_id, prompt)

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
    if not _check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id
    raw_thread_id = update.message.message_thread_id
    effective_thread_id = raw_thread_id if raw_thread_id is not None else 0
    send_thread_id = effective_thread_id if effective_thread_id > 0 else None

    topic = await db.get_topic(chat_id, effective_thread_id)
    if not topic:
        if effective_thread_id == 0:
            # User sent message in General thread without direct bind
            all_topics = await db.list_topics(chat_id)
            if all_topics:
                topic_lines = "\n".join([f"• *{t['topic_name']}* (`{t['workspace_path']}`)" for t in all_topics])
                await update.message.reply_text(
                    f"ℹ️ Kamu sedang mengirim pesan di thread *General*.\n\n"
                    f"*Topic workspace yang aktif:*\n{topic_lines}\n\n"
                    f"_Buka salah satu topic di atas untuk coding, atau ketik `/bind <nama_folder>` untuk menghubungkan thread General ke folder workspace._",
                    parse_mode=ParseMode.MARKDOWN
                )
            else:
                await update.message.reply_text(
                    "ℹ️ Selamat datang! Belum ada workspace yang aktif.\n"
                    "Buat project workspace baru dengan `/new <nama_project>` atau hubungkan dengan `/bind <nama_folder>`.",
                    parse_mode=ParseMode.MARKDOWN
                )
        else:
            await update.message.reply_text(
                f"⚠️ Topic ini (ID: `{effective_thread_id}`) belum terhubung ke workspace.\n"
                "Ketik `/bind <nama_folder>` untuk menghubungkannya.",
                parse_mode=ParseMode.MARKDOWN
            )
        return

    if agentapi.is_task_active(effective_thread_id):
        await update.message.reply_text(
            "⏳ Agent sedang memproses pesan sebelumnya di topic ini.\n"
            "Gunakan `/stop` jika ingin membatalkannya.",
            parse_mode=ParseMode.MARKDOWN
        )
        return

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
        uploads_dir = Path(topic["workspace_path"]) / "uploads"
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

    # Run agent execution task in background
    task = asyncio.create_task(
        _process_agent_prompt(context, chat_id, effective_thread_id, topic, prompt)
    )
    agentapi.register_active_task(effective_thread_id, task)

    def cleanup_task(t):
        agentapi.unregister_active_task(effective_thread_id)

    task.add_done_callback(cleanup_task)
