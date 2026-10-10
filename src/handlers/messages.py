import os
import asyncio
import inspect
from datetime import timedelta
from pathlib import Path
from typing import Optional, Any
from telegram import Update, ReactionTypeEmoji
from telegram.constants import ParseMode
from telegram.error import BadRequest, RetryAfter
from telegram.ext import ContextTypes

from .. import config
from .. import db
from .. import stt
from ..auth import check_auth
from ..formatting import deliver_markdown_message
from ..presentation import TelegramProgressSink
from ..tasks import registry as task_registry, QueueItem
from ..turn_runner import TurnRunner, TurnSession, TurnResult

# State tracker for Telegram media groups (albums)
# Key: f"{chat_id}:{media_group_id}" -> dict with primitive values & buffer list
_media_group_buffers: dict[str, dict[str, Any]] = {}
_media_group_tasks: dict[str, asyncio.Task] = {}


def cancel_media_groups() -> list[asyncio.Task]:
    """Cancels all active media group debounce tasks and clears buffers. Returns cancelled tasks."""
    cancelled = []
    for task in list(_media_group_tasks.values()):
        if not task.done():
            task.cancel()
            cancelled.append(task)
    _media_group_tasks.clear()
    _media_group_buffers.clear()
    return cancelled


def get_retry_delay(exc: RetryAfter) -> float:
    """Extracts retry delay in seconds from a Telegram RetryAfter exception, normalized to float."""
    ra = getattr(exc, "retry_after", 1.0)
    if isinstance(ra, timedelta):
        return ra.total_seconds()
    try:
        return float(ra)
    except (TypeError, ValueError):
        return 1.0


async def _set_reaction(
    bot: Any, chat_id: int, message_id: Optional[int], emoji: Optional[str] = "⚡"
) -> None:
    """Safely sets or clears an emoji reaction on a Telegram message (best effort)."""
    if not bot or not message_id or not chat_id:
        return

    reaction = [ReactionTypeEmoji(emoji=emoji)] if emoji else []
    try:
        fn = getattr(bot, "set_message_reaction", None)
        if callable(fn):
            res = fn(
                chat_id=chat_id,
                message_id=message_id,
                reaction=reaction,
            )
            if inspect.isawaitable(res):
                await res
        elif hasattr(bot, "bot") and callable(getattr(bot.bot, "set_message_reaction", None)):
            res = bot.bot.set_message_reaction(
                chat_id=chat_id,
                message_id=message_id,
                reaction=reaction,
            )
            if inspect.isawaitable(res):
                await res
    except Exception as e:
        config.logger.debug("Gagal menyetel reaksi Telegram: %s", e)


async def _safe_bot_edit_message_text(
    bot, chat_id: int, message_id: int, text: str, reply_markup=None
):
    try:
        await bot.edit_message_text(
            chat_id=chat_id,
            message_id=message_id,
            text=text,
            reply_markup=reply_markup,
            parse_mode=ParseMode.MARKDOWN,
        )
    except RetryAfter as e:
        delay = get_retry_delay(e)
        config.logger.warning("Telegram Flood Control: sleep %.1fs", delay)
        await asyncio.sleep(delay)
    except BadRequest as e:
        if "message is not modified" in str(e).lower():
            return
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text=text.replace("*", "").replace("_", "").replace("`", ""),
                reply_markup=reply_markup,
                parse_mode=None,
            )
        except RetryAfter as e2:
            delay = get_retry_delay(e2)
            config.logger.warning("Telegram Flood Control: sleep %.1fs", delay)
            await asyncio.sleep(delay)
        except BadRequest as e2:
            if "message is not modified" in str(e2).lower():
                return
            try:
                await bot.edit_message_reply_markup(
                    chat_id=chat_id, message_id=message_id, reply_markup=reply_markup
                )
            except Exception:
                pass
        except Exception:
            try:
                await bot.edit_message_reply_markup(
                    chat_id=chat_id, message_id=message_id, reply_markup=reply_markup
                )
            except Exception:
                pass
    except Exception:
        try:
            await bot.edit_message_text(
                chat_id=chat_id,
                message_id=message_id,
                text=text.replace("*", "").replace("_", "").replace("`", ""),
                reply_markup=reply_markup,
                parse_mode=None,
            )
        except Exception:
            try:
                await bot.edit_message_reply_markup(
                    chat_id=chat_id, message_id=message_id, reply_markup=reply_markup
                )
            except Exception:
                pass


async def send_long_message(
    bot_or_context: Any, chat_id: int, thread_id: Optional[int], text: str
) -> list[Any]:
    """Splits and sends long messages within Telegram's 4096 character limit using HTML formatting."""
    return await deliver_markdown_message(bot_or_context, chat_id, thread_id, text)


_send_long_message = send_long_message


async def _process_agent_prompt(
    context: Any,
    chat_id: int,
    thread_id: int,
    topic: Optional[dict],
    prompt: str,
    status_msg_id: Optional[int] = None,
    user_message_id: Optional[int] = None,
) -> None:
    bot = getattr(context, "bot", context)
    raw_ws = topic.get("workspace_path", "") if topic else ""
    workspace = raw_ws if (raw_ws and os.path.isdir(raw_ws)) else str(config.PROJECT_DIR)

    model = topic.get("model", config.DEFAULT_MODEL) if topic else config.DEFAULT_MODEL
    conv_id = topic.get("conversation_id") if topic else None

    session = TurnSession(
        chat_id=chat_id,
        thread_id=thread_id,
        conversation_id=conv_id,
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
        runner = TurnRunner()
        result: TurnResult = await runner.run_turn(
            prompt=prompt,
            session=session,
            sink=sink,
            cwd=workspace,
            model=model,
        )
        config.logger.info(
            "Turn completed for thread %d: conversation_id=%s, last_synced_step_index=%d, is_error=%s",
            thread_id,
            result.conversation_id,
            result.last_synced_step_index,
            result.is_error,
        )
        if result.is_error:
            await _set_reaction(bot, chat_id, user_message_id, None)
    except asyncio.CancelledError:
        config.logger.info("Task for thread %d was cancelled.", thread_id)
        await _set_reaction(bot, chat_id, user_message_id, None)
    except Exception as exc:
        config.logger.exception("Error executing turn for thread %d: %s", thread_id, exc)
        await _set_reaction(bot, chat_id, user_message_id, None)
    finally:
        await sink._safe_delete_status()


async def _flush_media_group(key: str, bot: Any = None) -> None:
    """Waits 0.6s debounce timer, then flushes buffered media group into task_registry."""
    current_task = asyncio.current_task()
    try:
        # Wait for debounce window and any in-flight downloads to complete (bounded by max iterations)
        for _ in range(10):
            await asyncio.sleep(0.6)
            buf = _media_group_buffers.get(key)
            if not buf:
                return
            if buf.get("pending", 0) > 0:
                continue
            break

        buf = _media_group_buffers.pop(key, None)
        if _media_group_tasks.get(key) is current_task:
            _media_group_tasks.pop(key, None)

        if not buf:
            return

        target_bot = bot or buf.get("bot")
        if not target_bot:
            config.logger.warning("No bot available for media group flush on key %s", key)
            return

        files: list[Path] = list(dict.fromkeys(buf.get("files", [])))
        captions: list[str] = list(
            dict.fromkeys(c.strip() for c in buf.get("captions", []) if c and c.strip())
        )
        combined_caption = " ".join(captions).strip()
        chat_id = buf["chat_id"]
        thread_id = buf["thread_id"]
        user_message_id = buf.get("user_message_id")
        send_thread_id = thread_id if thread_id > 0 else None

        if not files and not combined_caption:
            return

        # Prefer fresh topic metadata from DB if available
        topic = await db.get_topic(chat_id, thread_id) or buf.get("topic")

        if files:
            file_list_str = "\n".join(f"- `{Path(f).name}`" for f in files)
            prompt = f"Pengguna mengunggah {len(files)} file ke workspace:\n{file_list_str}"
            if combined_caption:
                prompt += f"\n\nPesan/Instruksi Pengguna: {combined_caption}"
        else:
            prompt = combined_caption

        status_msg_id = None
        try:
            status_msg = await target_bot.send_message(
                chat_id=chat_id, message_thread_id=send_thread_id, text="⚙️ Menghubungkan ke agen..."
            )
            status_msg_id = status_msg.message_id
        except Exception as e:
            config.logger.warning(
                "Could not send initial queue status for media group %s: %s", key, e
            )

        async def execute():
            await _process_agent_prompt(
                context=target_bot,
                chat_id=chat_id,
                thread_id=thread_id,
                topic=topic,
                prompt=prompt,
                status_msg_id=status_msg_id,
                user_message_id=user_message_id,
            )

        queue_item = QueueItem(prompt=prompt, execute_fn=execute)
        await task_registry.enqueue(thread_id, queue_item)
    except asyncio.CancelledError:
        raise
    except Exception as e:
        config.logger.error("Error flushing media group %s: %s", key, e, exc_info=True)
    finally:
        if _media_group_tasks.get(key) is current_task:
            _media_group_tasks.pop(key, None)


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

    # ⚡ Instant reaction for any incoming user message
    await _set_reaction(context.bot, chat_id, update.message.message_id, "⚡")

    topic = await db.get_topic(chat_id, effective_thread_id)

    if not topic:
        default_name = "General" if effective_thread_id == 0 else f"Thread-{effective_thread_id}"
        await db.save_topic(
            thread_id=effective_thread_id,
            chat_id=chat_id,
            topic_name=default_name,
            workspace_path=str(config.PROJECT_DIR),
            conversation_id=None,
            model=config.DEFAULT_MODEL,
            last_synced_step_index=0,
        )
        topic = await db.get_topic(chat_id, effective_thread_id)
        config.logger.info(
            "Auto-registered thread %d for project %s", effective_thread_id, config.PROJECT_DIR.name
        )

    prompt = ""

    # Ensure uploads directory and .gitignore exist for any file or audio storage
    uploads_dir = config.UPLOADS_DIR
    uploads_dir.mkdir(parents=True, exist_ok=True)
    gitignore_path = uploads_dir / ".gitignore"
    if not gitignore_path.exists():
        try:
            gitignore_path.write_text("*\n!.gitignore\n", encoding="utf-8")
        except Exception as e:
            config.logger.warning("Could not create .gitignore in uploads: %s", e)

    # 0. Media Group (Album) Debouncing & Aggregator
    media_group_id = getattr(update.message, "media_group_id", None)
    if isinstance(media_group_id, (str, int)) and (update.message.document or update.message.photo):
        key = f"{chat_id}:{media_group_id}"
        caption = update.message.caption or ""

        # Pre-validate document name and prevent path traversal before buffering
        doc_safe_name = None
        if update.message.document:
            doc = update.message.document
            raw_name = Path(doc.file_name).name if doc.file_name else f"doc_{doc.file_id}.bin"
            resolved_uploads = uploads_dir.resolve(strict=True)
            test_path = (resolved_uploads / raw_name).resolve()
            if not test_path.is_relative_to(resolved_uploads):
                config.logger.warning("Path traversal attempt blocked: %s", test_path)
                await update.message.reply_text("⚠️ Nama file tidak valid.")
                return

            existing_files = _media_group_buffers.get(key, {}).get("files", [])
            if test_path.exists() or test_path in existing_files:
                p = Path(raw_name)
                doc_safe_name = f"{p.stem}_{doc.file_id[:8]}{p.suffix}"
            else:
                doc_safe_name = raw_name

        # Register in buffer and track in-flight download count
        if key not in _media_group_buffers:
            _media_group_buffers[key] = {
                "bot": context.bot,
                "chat_id": chat_id,
                "thread_id": effective_thread_id,
                "topic": topic,
                "files": [],
                "captions": [caption.strip()] if caption and caption.strip() else [],
                "user_message_id": update.message.message_id,
                "pending": 1,
            }
        else:
            buf = _media_group_buffers[key]
            buf["pending"] = buf.get("pending", 0) + 1
            if caption and caption.strip():
                buf["captions"].append(caption.strip())
            if buf.get("user_message_id") is None:
                buf["user_message_id"] = update.message.message_id

        if key not in _media_group_tasks or _media_group_tasks[key].done():
            _media_group_tasks[key] = asyncio.create_task(_flush_media_group(key, context.bot))

        target_path = None
        try:
            if update.message.document:
                doc = update.message.document
                file = await context.bot.get_file(doc.file_id)
                target_path = (uploads_dir / doc_safe_name).resolve()
                await file.download_to_drive(custom_path=target_path)
            elif update.message.photo:
                photo = update.message.photo[-1]
                file = await context.bot.get_file(photo.file_id)
                target_path = (uploads_dir / f"photo_{photo.file_id}.jpg").resolve()
                await file.download_to_drive(custom_path=target_path)

            if target_path:
                buf = _media_group_buffers.get(key)
                if buf is not None:
                    buf["files"].append(target_path)
        except Exception as e:
            config.logger.error("Failed to download media group file: %s", e)
            await update.message.reply_text(f"❌ Gagal mengunduh file media: `{e}`")
        finally:
            buf = _media_group_buffers.get(key)
            if buf is not None:
                buf["pending"] = max(0, buf.get("pending", 1) - 1)

        return

    # 1. Voice Note STT
    if update.message.voice:
        if not config.ENABLE_VOICE:
            await update.message.reply_text("⚠️ Fitur Voice Note dinonaktifkan untuk agent ini (ENABLE_VOICE=false). Silakan kirim pesan teks.")
            return

        voice_path = None
        try:
            status_msg = await update.message.reply_text(
                "🎧 _Mendengarkan rekaman suaramu sebentar..._", parse_mode=ParseMode.MARKDOWN
            )
            file = await context.bot.get_file(update.message.voice.file_id)
            voice_path = uploads_dir / f"voice_{update.message.voice.file_id}.oga"

            await file.download_to_drive(custom_path=voice_path)
            prompt = await stt.transcribe_audio(voice_path)

            try:
                await status_msg.edit_text(f'🗣️ "_{prompt}_"', parse_mode=ParseMode.MARKDOWN)
            except Exception:
                try:
                    await status_msg.edit_text(f'🗣️ "{prompt}"')
                except Exception:
                    pass
        except Exception as e:
            config.logger.error("Failed to transcribe voice: %s", e)
            await update.message.reply_text(f"❌ Gagal mentranskripsikan audio: `{e}`")
            return
        finally:
            if voice_path and voice_path.exists():
                try:
                    voice_path.unlink()
                except Exception:
                    pass

    # 2. Text Message
    elif update.message.text:
        prompt = update.message.text.strip()

    # 3. Document or Photo
    elif update.message.document or update.message.photo:
        caption = update.message.caption or ""
        if update.message.document:
            doc = update.message.document
            file = await context.bot.get_file(doc.file_id)
            safe_name = Path(doc.file_name).name if doc.file_name else f"doc_{doc.file_id}.bin"
            resolved_uploads = uploads_dir.resolve(strict=True)
            target_path = (resolved_uploads / safe_name).resolve()

            # Prevent path traversal outside uploads_dir
            if not target_path.is_relative_to(resolved_uploads):
                config.logger.warning("Path traversal attempt blocked: %s", target_path)
                await update.message.reply_text("⚠️ Nama file tidak valid.")
                return

            if target_path.exists() and doc.file_name:
                p = Path(safe_name)
                safe_name = f"{p.stem}_{doc.file_id[:8]}{p.suffix}"
                target_path = (uploads_dir / safe_name).resolve()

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
    status_text = "🤔 Sebentar ..."
    if position > 0:
        status_text = (
            f"📥 Masuk antrean #{position}. Tunggu sebentar ya, saya selesaikan tugas sebelumnya!"
        )

    status_msg_id = None
    try:
        status_msg = await context.bot.send_message(
            chat_id=chat_id,
            message_thread_id=send_thread_id,
            text=status_text,
            parse_mode=ParseMode.MARKDOWN,
        )
        status_msg_id = status_msg.message_id
    except Exception as e:
        config.logger.warning("Could not send initial queue status: %s", e)

    async def execute():
        await _process_agent_prompt(
            context,
            chat_id,
            effective_thread_id,
            topic,
            prompt,
            status_msg_id,
            user_message_id=update.message.message_id if update.message else None,
        )

    item = QueueItem(prompt=prompt, execute_fn=execute)
    await task_registry.enqueue(effective_thread_id, item)
