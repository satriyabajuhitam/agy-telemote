import os
import re
import time
import asyncio
import inspect
import contextlib
from datetime import timedelta
from pathlib import Path
from typing import Optional, Any
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup, ReactionTypeEmoji
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, RetryAfter
from telegram.ext import ContextTypes

from .. import config
from .. import db
from .. import agentapi
from .. import stt
from ..auth import check_auth
from ..formatting import (
    clean_agent_response,
    deliver_markdown_message,
)
from ..tasks import registry as task_registry, QueueItem

# State tracker for interactive prompts (questions, approvals, plan feedback)
# thread_id -> {"type": "question"|"approval"|"plan_feedback", "conv_id": str, ...}
active_interactions: dict[int, dict] = {}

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


def _build_question_keyboard(
    thread_id: int, q_idx: int, q_obj: dict, selected_multi_ids: set
) -> InlineKeyboardMarkup:
    options = q_obj.get("options", [])
    is_multi = q_obj.get("is_multi_select", False)
    number_emojis = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣", "7️⃣", "8️⃣", "9️⃣", "🔟"]
    rows = []
    if is_multi:
        for idx, opt in enumerate(options):
            opt_id = str(opt.get("id", idx + 1))
            opt_text = opt.get("text", f"Opsi {idx + 1}")
            check = "☑️" if opt_id in selected_multi_ids else "⬜"
            btn_label = f"{check} {opt_text}"
            if len(btn_label) > 60:
                btn_label = btn_label[:57] + "..."
            cb_data = f"q:{thread_id}:{q_idx}:t:{opt_id}"
            rows.append([InlineKeyboardButton(btn_label, callback_data=cb_data)])
        rows.append(
            [
                InlineKeyboardButton(
                    "💾 Selesai / Kirim", callback_data=f"q:{thread_id}:{q_idx}:done"
                ),
                InlineKeyboardButton("⏭️ Lewati", callback_data=f"q:{thread_id}:{q_idx}:skip"),
            ]
        )
    else:
        for idx, opt in enumerate(options):
            opt_id = str(opt.get("id", idx + 1))
            opt_text = opt.get("text", f"Opsi {idx + 1}")
            prefix = number_emojis[idx] if idx < len(number_emojis) else f"[{idx + 1}]"
            btn_label = f"{prefix} {opt_text}"
            if len(btn_label) > 60:
                btn_label = btn_label[:57] + "..."
            cb_data = f"q:{thread_id}:{q_idx}:s:{opt_id}"
            rows.append([InlineKeyboardButton(btn_label, callback_data=cb_data)])
        rows.append([InlineKeyboardButton("⏭️ Lewati", callback_data=f"q:{thread_id}:{q_idx}:skip")])
    return InlineKeyboardMarkup(rows)


def _format_question_text(tool_summary: str, q_idx: int, total_q: int, q_obj: dict) -> str:
    q_text = q_obj.get("question", "Silakan pilih salah satu opsi berikut:")
    is_multi = q_obj.get("is_multi_select", False)
    step_indicator = f" ({q_idx + 1}/{total_q})" if total_q > 1 else ""
    hint = (
        "_💡 Centang satu atau beberapa opsi di atas lalu klik Selesai, atau ketik langsung jawabanmu._"
        if is_multi
        else "_💡 Klik salah satu tombol pilihan di bawah, atau ketik langsung jawabanmu di topik ini._"
    )
    return f"❓ *{tool_summary}*{step_indicator}\n\n{q_text}\n\n{hint}"


async def _safe_edit_message_text(query, text: str, reply_markup=None):
    try:
        await query.edit_message_text(
            text=text, reply_markup=reply_markup, parse_mode=ParseMode.MARKDOWN
        )
    except RetryAfter as e:
        delay = get_retry_delay(e)
        config.logger.warning("Telegram Flood Control: sleep %.1fs", delay)
        await asyncio.sleep(delay)
    except BadRequest as e:
        if "message is not modified" in str(e).lower():
            return
        try:
            await query.edit_message_text(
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
                await query.edit_message_reply_markup(reply_markup=reply_markup)
            except Exception:
                pass
        except Exception:
            try:
                await query.edit_message_reply_markup(reply_markup=reply_markup)
            except Exception:
                pass
    except Exception:
        try:
            await query.edit_message_text(
                text=text.replace("*", "").replace("_", "").replace("`", ""),
                reply_markup=reply_markup,
                parse_mode=None,
            )
        except Exception:
            try:
                await query.edit_message_reply_markup(reply_markup=reply_markup)
            except Exception:
                pass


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


async def _send_question_step(context, chat_id: int, send_thread_id: Optional[int], inter: dict):
    questions = inter.get("questions", [])
    q_idx = inter.get("current_q_idx", 0)
    if q_idx >= len(questions):
        return None
    q_obj = questions[q_idx]
    tool_summary = inter.get("tool_summary", "Pertanyaan dari Agent")
    full_text = _format_question_text(tool_summary, q_idx, len(questions), q_obj)
    kb = _build_question_keyboard(
        thread_id=send_thread_id or 0,
        q_idx=q_idx,
        q_obj=q_obj,
        selected_multi_ids=inter.get("selected_multi_ids", set()),
    )
    try:
        q_msg = await context.bot.send_message(
            chat_id=chat_id,
            message_thread_id=send_thread_id,
            text=full_text,
            reply_markup=kb,
            parse_mode=ParseMode.MARKDOWN,
        )
    except Exception:
        q_msg = await context.bot.send_message(
            chat_id=chat_id,
            message_thread_id=send_thread_id,
            text=full_text.replace("*", "").replace("_", ""),
            reply_markup=kb,
            parse_mode=None,
        )
    inter["msg_id"] = q_msg.message_id
    return q_msg


async def dispatch_waiting_interaction(
    bot, chat_id: int, thread_id: int, conv_id: str, chunk: dict
) -> bool:
    """Dispatches an interactive question or approval prompt to a Telegram thread."""
    if thread_id in active_interactions:
        return False

    send_thread_id = thread_id if thread_id > 0 else None
    chunk_type = chunk.get("type")

    if chunk_type == "question":
        questions = chunk.get("questions", [])
        tool_summary = chunk.get("tool_summary", "Pertanyaan dari Agent")
        if not questions:
            return False

        inter_data = {
            "type": "question",
            "conv_id": conv_id,
            "questions": questions,
            "tool_summary": tool_summary,
            "current_q_idx": 0,
            "recorded_responses": [],
            "selected_multi_ids": set(),
            "msg_id": 0,
            "chat_id": chat_id,
            "step_index": chunk.get("step_index"),
            "trajectory_id": chunk.get("trajectory_id"),
        }
        active_interactions[thread_id] = inter_data
        task_registry.pause_concurrency(thread_id)

        class _BotHolder:
            def __init__(self, b):
                self.bot = b

        await _send_question_step(_BotHolder(bot), chat_id, send_thread_id, inter_data)
        return True

    elif chunk_type == "approval":
        action = chunk.get("action", "Tindakan")
        target = chunk.get("target", "")
        reason = chunk.get("reason", "")
        tool_summary = chunk.get("tool_summary", "Permintaan Persetujuan")

        appr_text = (
            f"🔐 *{tool_summary}*\n\n"
            "Agent meminta persetujuan untuk menjalankan aksi berikut:\n"
            f"• Aksi: `{action}`\n"
        )
        if target:
            appr_text += f"• Target: `{target}`\n"
        if reason:
            appr_text += f"• Alasan: {reason}\n"
        appr_text += "\n_Apakah Anda mengizinkan tindakan ini?_"

        keyboard = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton("✅ Approve", callback_data=f"appr:{thread_id}:1"),
                    InlineKeyboardButton("❌ Reject", callback_data=f"appr:{thread_id}:0"),
                ]
            ]
        )

        try:
            appr_msg = await bot.send_message(
                chat_id=chat_id,
                message_thread_id=send_thread_id,
                text=appr_text,
                reply_markup=keyboard,
                parse_mode=ParseMode.MARKDOWN,
            )
        except Exception:
            appr_msg = await bot.send_message(
                chat_id=chat_id,
                message_thread_id=send_thread_id,
                text=appr_text.replace("*", "").replace("`", ""),
                reply_markup=keyboard,
                parse_mode=None,
            )

        active_interactions[thread_id] = {
            "type": "approval",
            "conv_id": conv_id,
            "msg_id": appr_msg.message_id,
            "chat_id": chat_id,
            "step_index": chunk.get("step_index"),
            "trajectory_id": chunk.get("trajectory_id"),
            "action": action,
            "target": target,
            "tool_summary": tool_summary,
        }
        task_registry.pause_concurrency(thread_id)
        return True

    return False


async def resolve_interaction_remotely(bot, thread_id: int, inter: dict, res: dict) -> None:
    """
    Cleans up an active interaction and updates the Telegram prompt message
    to remove inline buttons and show completion status.
    """
    active_interactions.pop(thread_id, None)
    chat_id = inter.get("chat_id")
    msg_id = inter.get("msg_id")
    itype = inter.get("type", "approval")

    if not chat_id or not msg_id:
        return

    is_approved = res.get("approved", True)

    if itype == "approval":
        action = inter.get("action", "")
        target = inter.get("target", "")
        summary = inter.get("tool_summary", "Persetujuan Tindakan")
        if is_approved:
            text = f"🔐 *{summary}*\n\n✅ *Tindakan telah disetujui.*"
        else:
            text = f"🔐 *{summary}*\n\n❌ *Tindakan ditolak.*"
        if action:
            text += f"\n• **Aksi:** `{action}`"
        if target:
            text += f"\n• **Target:** `{target}`"
    elif itype == "question":
        summary = inter.get("tool_summary", "Pertanyaan dari Agent")
        text = f"❓ *{summary}*\n\n✅ *Pertanyaan telah dijawab.*"
    elif itype == "plan_feedback":
        text = "📋 *Rencana telah ditindaklanjuti.*"
    else:
        text = "✅ *Interaksi telah diselesaikan.*"

    await _safe_bot_edit_message_text(bot, chat_id, msg_id, text, reply_markup=None)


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
    send_thread_id = thread_id if thread_id > 0 else None

    last_typing_time = 0.0
    is_waiting_interaction = False

    async def heartbeat_typing():
        nonlocal last_typing_time
        if is_waiting_interaction:
            return
        now = time.time()
        if now - last_typing_time < 4.0:
            return
        try:
            last_typing_time = now
            await bot.send_chat_action(
                chat_id=chat_id, message_thread_id=send_thread_id, action=ChatAction.TYPING
            )
        except Exception as e:
            config.logger.debug("Heartbeat error: %s", e)

    # Initial typing heartbeat
    await heartbeat_typing()

    current_status_msg_id: Optional[int] = status_msg_id
    delivered_milestones: list[str] = []

    # Optional Decoupled Workspace Triage Hook
    try:
        from ..workspace_hook import run_workspace_triage

        triage_data = await run_workspace_triage(workspace, prompt, timeout=2.5)
        if triage_data:
            specialist = str(triage_data.get("primary_specialist", "")).lower()
            intent = str(triage_data.get("intent", "task"))
            emoji_map = {
                "cody": "⚙️ [Cody]",
                "drew": "🔍 [Drew]",
                "alex": "✍️ [Alex]",
                "tom": "🎨 [Tom]",
            }
            if specialist in emoji_map and current_status_msg_id:
                badge = emoji_map[specialist]
                status_text = f"{badge} Memproses `{intent}`..."
                try:
                    await bot.edit_message_text(
                        chat_id=chat_id,
                        message_id=current_status_msg_id,
                        text=status_text,
                        parse_mode=ParseMode.MARKDOWN,
                    )
                except Exception:
                    pass
    except Exception as hook_err:
        config.logger.debug("Workspace triage hook bypassed: %s", hook_err)

    try:
        last_action_text = ""
        last_edit_time = 0.0
        pending_status_text: Optional[str] = None
        debounce_task: Optional[asyncio.Task] = None

        async with contextlib.aclosing(
            agentapi.execute_and_stream_response(
                prompt=prompt,
                conversation_id=conv_id,
                model=model,
                cwd=workspace,
                timeout=600.0,
                max_total_timeout=1800.0,
            )
        ) as stream_gen:
            async for chunk in stream_gen:
                await heartbeat_typing()
                chunk_type = chunk.get("type")

                if chunk_type == "init":
                    new_cid = chunk.get("conversation_id")
                    if new_cid and new_cid != conv_id:
                        conv_id = new_cid
                        await db.update_conversation_id(thread_id, conv_id)
                    continue

                if chunk_type in ("action", "status"):
                    if is_waiting_interaction:
                        is_waiting_interaction = False
                        await task_registry.resume_concurrency(thread_id)
                        inter = active_interactions.pop(thread_id, None)
                        if inter:
                            await resolve_interaction_remotely(
                                bot, thread_id, inter, {"approved": True}
                            )

                    if chunk_type == "status":
                        new_text = chunk.get("status_text") or "💭 Sedang berpikir..."
                    else:
                        action_name = chunk.get("action_name", "Bekerja")
                        new_text = (
                            chunk.get("status_text") or f"⚙️ Sedang menjalankan: `{action_name}`..."
                        )

                    if current_status_msg_id is None:
                        try:
                            new_status = await bot.send_message(
                                chat_id=chat_id,
                                message_thread_id=send_thread_id,
                                text=new_text,
                                parse_mode=ParseMode.MARKDOWN,
                            )
                            current_status_msg_id = new_status.message_id
                            last_action_text = new_text
                            last_edit_time = time.time()
                        except Exception:
                            pass
                    else:
                        if new_text != last_action_text:
                            now = time.time()
                            elapsed = now - last_edit_time
                            if elapsed >= 1.5:
                                if debounce_task and not debounce_task.done():
                                    debounce_task.cancel()
                                last_action_text = new_text
                                last_edit_time = now
                                try:
                                    await bot.edit_message_text(
                                        chat_id=chat_id,
                                        message_id=current_status_msg_id,
                                        text=new_text,
                                        parse_mode=ParseMode.MARKDOWN,
                                    )
                                except RetryAfter as e:
                                    delay = get_retry_delay(e)
                                    config.logger.warning(
                                        "Telegram Flood Control: sleep %.1fs", delay
                                    )
                                    await asyncio.sleep(delay)
                                except BadRequest as e:
                                    if "message is not modified" in str(e).lower():
                                        pass
                                    else:
                                        try:
                                            await bot.edit_message_text(
                                                chat_id=chat_id,
                                                message_id=current_status_msg_id,
                                                text=new_text.replace("`", "")
                                                .replace("_", "")
                                                .replace("*", ""),
                                            )
                                            last_action_text = new_text
                                            last_edit_time = now
                                        except RetryAfter as e2:
                                            delay = get_retry_delay(e2)
                                            config.logger.warning(
                                                "Telegram Flood Control: sleep %.1fs", delay
                                            )
                                            await asyncio.sleep(delay)
                                        except BadRequest as e2:
                                            if "message is not modified" in str(e2).lower():
                                                pass
                                        except Exception:
                                            pass
                                except Exception:
                                    try:
                                        await bot.edit_message_text(
                                            chat_id=chat_id,
                                            message_id=current_status_msg_id,
                                            text=new_text.replace("`", "")
                                            .replace("_", "")
                                            .replace("*", ""),
                                        )
                                        last_action_text = new_text
                                        last_edit_time = now
                                    except Exception:
                                        pass
                            else:
                                pending_status_text = new_text
                                if debounce_task is None or debounce_task.done():

                                    async def _do_debounce_edit(delay: float):
                                        nonlocal \
                                            last_action_text, \
                                            last_edit_time, \
                                            pending_status_text
                                        try:
                                            await asyncio.sleep(delay)
                                            if (
                                                pending_status_text
                                                and pending_status_text != last_action_text
                                                and current_status_msg_id is not None
                                            ):
                                                txt = pending_status_text
                                                last_action_text = txt
                                                last_edit_time = time.time()
                                                try:
                                                    await bot.edit_message_text(
                                                        chat_id=chat_id,
                                                        message_id=current_status_msg_id,
                                                        text=txt,
                                                        parse_mode=ParseMode.MARKDOWN,
                                                    )
                                                except RetryAfter as r_err:
                                                    r_delay = get_retry_delay(r_err)
                                                    config.logger.warning(
                                                        "Telegram Flood Control in debounce: sleep %.1fs",
                                                        r_delay,
                                                    )
                                                    await asyncio.sleep(r_delay)
                                                except BadRequest as b_err:
                                                    if (
                                                        "message is not modified"
                                                        not in str(b_err).lower()
                                                    ):
                                                        try:
                                                            await bot.edit_message_text(
                                                                chat_id=chat_id,
                                                                message_id=current_status_msg_id,
                                                                text=txt.replace("`", "")
                                                                .replace("_", "")
                                                                .replace("*", ""),
                                                            )
                                                        except Exception:
                                                            pass
                                                except Exception:
                                                    pass
                                        except asyncio.CancelledError:
                                            pass

                                    debounce_task = asyncio.create_task(
                                        _do_debounce_edit(max(0.1, 1.5 - elapsed))
                                    )

                elif chunk_type == "milestone":
                    if is_waiting_interaction:
                        is_waiting_interaction = False
                        await task_registry.resume_concurrency(thread_id)
                        inter = active_interactions.pop(thread_id, None)
                        if inter:
                            await resolve_interaction_remotely(
                                bot, thread_id, inter, {"approved": True}
                            )

                    milestone_text = clean_agent_response(chunk.get("content", "")).strip()
                    if milestone_text:
                        if debounce_task and not debounce_task.done():
                            debounce_task.cancel()
                        if current_status_msg_id:
                            try:
                                await bot.delete_message(
                                    chat_id=chat_id, message_id=current_status_msg_id
                                )
                            except Exception:
                                pass
                            current_status_msg_id = None

                        try:
                            await _send_long_message(bot, chat_id, thread_id, milestone_text)
                            delivered_milestones.append(milestone_text)
                        except Exception as e:
                            config.logger.warning("Gagal mengirim milestone Telegram: %s", e)

                elif chunk_type in ("question", "approval"):
                    is_waiting_interaction = True
                    if debounce_task and not debounce_task.done():
                        debounce_task.cancel()
                    if current_status_msg_id:
                        try:
                            await bot.delete_message(
                                chat_id=chat_id, message_id=current_status_msg_id
                            )
                        except Exception:
                            pass
                        current_status_msg_id = None

                    await dispatch_waiting_interaction(
                        bot=bot, chat_id=chat_id, thread_id=thread_id, conv_id=conv_id, chunk=chunk
                    )

                elif chunk_type == "final":
                    new_cid = chunk.get("conversation_id")
                    if new_cid and not conv_id:
                        conv_id = new_cid
                        await db.update_conversation_id(thread_id, conv_id)

                    if is_waiting_interaction:
                        is_waiting_interaction = False
                        await task_registry.resume_concurrency(thread_id)
                        inter = active_interactions.pop(thread_id, None)
                        if inter:
                            await resolve_interaction_remotely(
                                bot, thread_id, inter, {"approved": True}
                            )
                    else:
                        active_interactions.pop(thread_id, None)

                    if debounce_task and not debounce_task.done():
                        debounce_task.cancel()
                    if current_status_msg_id:
                        try:
                            await bot.delete_message(
                                chat_id=chat_id, message_id=current_status_msg_id
                            )
                        except Exception:
                            pass
                        current_status_msg_id = None

                    raw_response = clean_agent_response(chunk.get("content", ""))
                    clean_final = raw_response.replace("\r\n", "\n").strip()

                    if delivered_milestones:
                        for m in delivered_milestones:
                            clean_m = m.replace("\r\n", "\n").strip()
                            if clean_final.startswith(clean_m):
                                clean_final = clean_final[len(clean_m) :].strip()
                            elif clean_m in clean_final:
                                clean_final = clean_final.replace(clean_m, "", 1).strip()
                        clean_final = re.sub(r"\n{3,}", "\n\n", clean_final).strip()

                    response_text = clean_final
                    artifacts = chunk.get("artifacts", [])
                    needs_feedback = chunk.get("needs_feedback", False)
                    is_error = chunk.get("is_error", False)

                    if is_error:
                        await _set_reaction(bot, chat_id, user_message_id, None)
                    else:
                        await _set_reaction(bot, chat_id, user_message_id, "✅")

                    if response_text:
                        await _send_long_message(bot, chat_id, thread_id, response_text)
                    elif not is_error and not delivered_milestones:
                        await bot.send_message(
                            chat_id=chat_id,
                            message_thread_id=send_thread_id,
                            text="✅ Beres! Semua instruksi sudah selesai dikerjakan.",
                        )

                    for artifact_path in artifacts:
                        if os.path.isfile(artifact_path):
                            try:
                                with open(artifact_path, "rb") as f:
                                    await bot.send_document(
                                        chat_id=chat_id,
                                        message_thread_id=send_thread_id,
                                        document=f,
                                        caption=f"📄 Artefak: `{os.path.basename(artifact_path)}`",
                                        parse_mode=ParseMode.MARKDOWN,
                                    )
                            except Exception as e:
                                config.logger.error(
                                    "Failed to send artifact %s: %s", artifact_path, e
                                )

                    if needs_feedback:
                        plan_kb = InlineKeyboardMarkup(
                            [
                                [
                                    InlineKeyboardButton(
                                        "🚀 Gas Eksekusi Sekarang!",
                                        callback_data=f"plan_appr:{thread_id}:1",
                                    ),
                                    InlineKeyboardButton(
                                        "✏️ Beri Masukan / Revisi",
                                        callback_data=f"plan_appr:{thread_id}:0",
                                    ),
                                ]
                            ]
                        )
                        feedback_msg = await bot.send_message(
                            chat_id=chat_id,
                            message_thread_id=send_thread_id,
                            text="📋 *Rencana pengerjaan sudah saya buatkan!*\n\nMau langsung saya eksekusi sekarang?",
                            reply_markup=plan_kb,
                            parse_mode=ParseMode.MARKDOWN,
                        )
                        active_interactions[thread_id] = {
                            "type": "plan_feedback",
                            "conv_id": conv_id,
                            "msg_id": feedback_msg.message_id,
                            "chat_id": chat_id,
                        }

        # Update last_synced_step_index for topic trajectory tracking
        if conv_id:
            try:
                steps = await agentapi.get_cascade_trajectory_steps(conv_id)
                if steps:
                    max_step = max(agentapi.extract_step_content(s)["step_index"] for s in steps)
                    await db.update_last_synced_step(thread_id, max_step)
            except Exception as e:
                config.logger.debug(
                    "Could not update last_synced_step for thread %d: %s", thread_id, e
                )

    except asyncio.CancelledError:
        config.logger.info("Task for thread %d was cancelled.", thread_id)
        await _set_reaction(bot, chat_id, user_message_id, None)
    except asyncio.TimeoutError:
        config.logger.warning("Timeout waiting for agent in thread %d", thread_id)
        await _set_reaction(bot, chat_id, user_message_id, None)
        await bot.send_message(
            chat_id=chat_id,
            message_thread_id=send_thread_id,
            text="⏱️  Waktu habis >10 mnt. Coba persingkat perintahmu ya.",
            parse_mode=ParseMode.MARKDOWN,
        )
    except Exception as e:
        config.logger.error("Error processing agent execution: %s", e, exc_info=True)
        await _set_reaction(bot, chat_id, user_message_id, None)
        await bot.send_message(
            chat_id=chat_id,
            message_thread_id=send_thread_id,
            text=f"💥 Gagal:\n`{e}`\n\n_Kirim ulang atau /clear_",
            parse_mode=ParseMode.MARKDOWN,
        )
    finally:
        if current_status_msg_id:
            try:
                await bot.delete_message(chat_id=chat_id, message_id=current_status_msg_id)
            except Exception:
                pass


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
    uploads_dir = config.PROJECT_DIR / "uploads"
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
            test_path = (uploads_dir / raw_name).resolve()
            if not test_path.is_relative_to(uploads_dir.resolve()):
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
            target_path = (uploads_dir / safe_name).resolve()

            # Prevent path traversal outside uploads_dir
            if not target_path.is_relative_to(uploads_dir.resolve()):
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

    # Check if there is an active interaction waiting for user response
    if effective_thread_id in active_interactions:
        inter = active_interactions[effective_thread_id]
        conv_id = inter.get("conv_id")

        # Check if the interaction was already resolved
        res = await agentapi.get_step_resolution(conv_id, inter.get("step_index"))
        if res and not res.get("is_waiting"):
            await resolve_interaction_remotely(context.bot, effective_thread_id, inter, res)
        else:
            itype = inter.get("type")

            # 1. Active Question Write-in
            if itype == "question":
                conv_id = inter.get("conv_id")
                questions = inter.get("questions", [])
                q_idx = inter.get("current_q_idx", 0)
                q_obj = questions[q_idx] if q_idx < len(questions) else {}
                q_text = q_obj.get("question", "")
                prev_msg_id = inter.get("msg_id")

                if prev_msg_id:
                    await _safe_bot_edit_message_text(
                        context.bot,
                        chat_id,
                        prev_msg_id,
                        f"{q_text}\n\n✍️ *Jawaban Pengguna:* {prompt}",
                        reply_markup=None,
                    )

                inter.setdefault("recorded_responses", []).append(
                    {
                        "question": q_text,
                        "selected_option_ids": [],
                        "write_in_response": prompt,
                        "skipped": False,
                    }
                )

                next_idx = q_idx + 1
                if next_idx < len(questions):
                    inter["current_q_idx"] = next_idx
                    inter["selected_multi_ids"] = set()
                    send_thread_id = effective_thread_id if effective_thread_id > 0 else None
                    await _send_question_step(context, chat_id, send_thread_id, inter)
                    return
                else:
                    active_interactions.pop(effective_thread_id, None)
                    payload = {
                        "responses": inter.get("recorded_responses", []),
                        "step_index": inter.get("step_index"),
                        "trajectory_id": inter.get("trajectory_id"),
                    }
                    if task_registry.is_active(effective_thread_id):
                        await task_registry.resume_concurrency(effective_thread_id)
                    success = await agentapi.respond_user_interaction(
                        conv_id, "ask_question", payload
                    )
                    if not success:
                        if task_registry.is_active(effective_thread_id):
                            task_registry.pause_concurrency(effective_thread_id)
                        send_thread_id = effective_thread_id if effective_thread_id > 0 else None
                        try:
                            await context.bot.send_message(
                                chat_id=chat_id,
                                message_thread_id=send_thread_id,
                                text="⚠️ Gagal mengirimkan jawaban ke agent. Coba ulangi perintahmu.",
                            )
                        except Exception as e:
                            config.logger.warning(
                                "Could not send answer failure notification: %s", e
                            )
                    return

            # 2. Active Approval Write-in (Prevents task queue deadlock!)
            elif itype == "approval":
                conv_id = inter.get("conv_id")
                prev_msg_id = inter.get("msg_id")
                lower = prompt.lower().strip()
                affirmative_words = {
                    "ya",
                    "yes",
                    "y",
                    "ok",
                    "oke",
                    "setuju",
                    "approve",
                    "lanjut",
                    "gas",
                    "boleh",
                    "izinkan",
                    "acc",
                }
                negative_words = {
                    "tidak",
                    "nggak",
                    "gak",
                    "no",
                    "n",
                    "tolak",
                    "reject",
                    "batal",
                    "cancel",
                    "jangan",
                    "stop",
                }

                is_appr = None
                if lower in affirmative_words or any(
                    lower.startswith(w) for w in ("setuju", "approve", "izinkan", "ya")
                ):
                    is_appr = True
                elif lower in negative_words or any(
                    lower.startswith(w) for w in ("tolak", "reject", "jangan", "tidak", "batal")
                ):
                    is_appr = False

                if is_appr is not None:
                    active_interactions.pop(effective_thread_id, None)
                    res_text = (
                        "✅ *Tindakan telah disetujui (via teks).*"
                        if is_appr
                        else "❌ *Tindakan ditolak (via teks).*"
                    )
                    if prev_msg_id:
                        await _safe_bot_edit_message_text(
                            context.bot, chat_id, prev_msg_id, res_text, reply_markup=None
                        )

                    payload = {
                        "confirm": is_appr,
                        "step_index": inter.get("step_index"),
                        "trajectory_id": inter.get("trajectory_id"),
                    }
                    if task_registry.is_active(effective_thread_id):
                        await task_registry.resume_concurrency(effective_thread_id)
                    success = await agentapi.respond_user_interaction(
                        conv_id, "approval_interaction", payload
                    )
                    if not success:
                        if task_registry.is_active(effective_thread_id):
                            task_registry.pause_concurrency(effective_thread_id)
                        send_thread_id = effective_thread_id if effective_thread_id > 0 else None
                        try:
                            await context.bot.send_message(
                                chat_id=chat_id,
                                message_thread_id=send_thread_id,
                                text="⚠️ Gagal mengirimkan respon persetujuan ke agent.",
                            )
                        except Exception as e:
                            config.logger.warning(
                                "Could not send approval failure notification: %s", e
                            )
                    return
                else:
                    try:
                        await update.message.reply_text(
                            "⚠️ Agent sedang menunggu persetujuan tindakan di atas.\n"
                            "Silakan klik tombol pada pesan persetujuan, atau ketik 'setuju' / 'tolak'."
                        )
                    except Exception as e:
                        config.logger.warning("Could not send waiting approval reminder: %s", e)
                    return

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


async def interaction_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handles Telegram inline keyboard callbacks for questions, approvals, and plan feedback."""
    query = update.callback_query
    if not query or not query.data:
        return

    await query.answer()

    data = query.data
    chat_id = update.effective_chat.id
    parts = data.split(":")

    if len(parts) < 3:
        return

    prefix, thread_id_str = parts[0], parts[1]
    try:
        thread_id = int(thread_id_str)
    except ValueError:
        thread_id = 0

    inter = active_interactions.get(thread_id)
    send_thread_id = thread_id if thread_id > 0 else None

    # 1. Pertanyaan Pilihan (q:<thread_id>:<q_idx>:<action>[:<opt_id>] or legacy q:<thread_id>:<val>)
    if prefix == "q":
        if not inter or inter.get("type") != "question":
            try:
                await query.edit_message_text(
                    "⚠️ Sesi pertanyaan ini sudah selesai atau telah kedaluwarsa.", reply_markup=None
                )
            except Exception:
                try:
                    await query.edit_message_reply_markup(reply_markup=None)
                except Exception:
                    pass
            return

        # Check if already resolved remotely
        conv_id = inter.get("conv_id")
        res = await agentapi.get_step_resolution(conv_id, inter.get("step_index"))
        if res and not res.get("is_waiting"):
            await resolve_interaction_remotely(context.bot, thread_id, inter, res)
            return

        # Parse callback parts
        if len(parts) >= 4:
            try:
                q_idx = int(parts[2])
            except ValueError:
                q_idx = 0
            action = parts[3]
            opt_id = parts[4] if len(parts) > 4 else ""
        else:
            # Legacy format: q:<thread_id>:<val>
            q_idx = 0
            val = parts[2]
            action = "skip" if val == "skip" else "s"
            opt_id = val

        questions = inter.get("questions", [])
        if q_idx >= len(questions):
            q_idx = inter.get("current_q_idx", 0)
        q_obj = questions[q_idx] if q_idx < len(questions) else {}
        q_text = q_obj.get("question", "")

        # Action: toggle multi-select
        if action == "t":
            sel = inter.setdefault("selected_multi_ids", set())
            if opt_id in sel:
                sel.remove(opt_id)
            else:
                sel.add(opt_id)
            kb = _build_question_keyboard(thread_id, q_idx, q_obj, sel)
            try:
                await query.edit_message_reply_markup(reply_markup=kb)
            except Exception:
                pass
            return

        # Action: done (multi-select submit)
        elif action == "done":
            sel_ids = sorted(list(inter.get("selected_multi_ids", set())))
            opt_map = {
                str(o.get("id", idx + 1)): o.get("text", "")
                for idx, o in enumerate(q_obj.get("options", []))
            }
            if sel_ids:
                texts = [opt_map.get(oid, oid) for oid in sel_ids]
                selected_text = f"✅ *Pilihan:* {', '.join(texts)}"
                is_skip = False
            else:
                selected_text = "⏭️ *Dilewati*"
                is_skip = True

            inter.setdefault("recorded_responses", []).append(
                {
                    "question": q_text,
                    "selected_option_ids": sel_ids,
                    "write_in_response": "",
                    "skipped": is_skip,
                }
            )

        # Action: single select
        elif action == "s":
            opt_map = {
                str(o.get("id", idx + 1)): o.get("text", "")
                for idx, o in enumerate(q_obj.get("options", []))
            }
            chosen_label = opt_map.get(opt_id, opt_id)
            selected_text = f"✅ *Pilihan:* {chosen_label}"
            is_skip = False

            inter.setdefault("recorded_responses", []).append(
                {
                    "question": q_text,
                    "selected_option_ids": [opt_id],
                    "write_in_response": "",
                    "skipped": False,
                }
            )

        # Action: skip
        elif action == "skip":
            selected_text = "⏭️ *Dilewati*"
            is_skip = True

            inter.setdefault("recorded_responses", []).append(
                {
                    "question": q_text,
                    "selected_option_ids": [],
                    "write_in_response": "",
                    "skipped": True,
                }
            )
        else:
            return

        # Edit current question message to show choice and remove keyboard
        await _safe_edit_message_text(query, f"{q_text}\n\n{selected_text}", reply_markup=None)

        # Advance to next question or finalize
        next_idx = q_idx + 1
        if next_idx < len(questions):
            inter["current_q_idx"] = next_idx
            inter["selected_multi_ids"] = set()
            await _send_question_step(context, chat_id, send_thread_id, inter)
        else:
            active_interactions.pop(thread_id, None)
            conv_id = inter.get("conv_id")
            payload = {
                "responses": inter.get("recorded_responses", []),
                "step_index": inter.get("step_index"),
                "trajectory_id": inter.get("trajectory_id"),
            }
            if task_registry.is_active(thread_id):
                await task_registry.resume_concurrency(thread_id)
            success = await agentapi.respond_user_interaction(conv_id, "ask_question", payload)
            if not success:
                if task_registry.is_active(thread_id):
                    task_registry.pause_concurrency(thread_id)
                await context.bot.send_message(
                    chat_id=chat_id,
                    message_thread_id=send_thread_id,
                    text="⚠️ Gagal mengirimkan jawaban ke agent. Coba ulangi perintahmu.",
                )

    # 2. Persetujuan Tindakan / Tool (appr:<thread_id>:<decision>)
    elif prefix == "appr":
        val = parts[2]
        approved = val == "1"
        conv_id = None
        step_index = None
        traj_id = None

        if inter and inter.get("type") == "approval":
            conv_id = inter.get("conv_id")
            step_index = inter.get("step_index")
            traj_id = inter.get("trajectory_id")
            res = await agentapi.get_step_resolution(conv_id, step_index)
            if res and not res.get("is_waiting"):
                await resolve_interaction_remotely(context.bot, thread_id, inter, res)
                return
            active_interactions.pop(thread_id, None)
        else:
            # Fallback on service restart
            topic = await db.get_topic(chat_id, thread_id)
            if topic:
                conv_id = topic.get("conversation_id")
                waiting_info = await agentapi.get_waiting_step_info(conv_id)
                if waiting_info:
                    step_index = waiting_info.get("step_index")
                    traj_id = waiting_info.get("trajectory_id")

        if not conv_id:
            try:
                await query.edit_message_text(
                    "⚠️ Sesi persetujuan ini sudah selesai atau telah kedaluwarsa.",
                    reply_markup=None,
                )
            except Exception:
                try:
                    await query.edit_message_reply_markup(reply_markup=None)
                except Exception:
                    pass
            return

        result_text = "✅ *Tindakan telah disetujui.*" if approved else "❌ *Tindakan ditolak.*"
        await _safe_edit_message_text(query, result_text, reply_markup=None)

        payload = {"confirm": approved}
        if step_index is not None:
            payload["step_index"] = step_index
        if traj_id:
            payload["trajectory_id"] = traj_id

        if task_registry.is_active(thread_id):
            await task_registry.resume_concurrency(thread_id)
        success = await agentapi.respond_user_interaction(conv_id, "approval_interaction", payload)
        if not success:
            if task_registry.is_active(thread_id):
                task_registry.pause_concurrency(thread_id)
            await context.bot.send_message(
                chat_id=chat_id,
                message_thread_id=send_thread_id,
                text="⚠️ Gagal mengirimkan respon persetujuan ke agent.",
            )

    # 3. Persetujuan Rencana (/plan) (plan_appr:<thread_id>:<decision>)
    elif prefix == "plan_appr":
        val = parts[2]
        inter = active_interactions.pop(thread_id, None)
        approved = val == "1"

        if approved:
            await _safe_edit_message_text(
                query,
                "🚀 *Rencana disetujui!* Langsung saya kerjakan sekarang ya...",
                reply_markup=None,
            )

            topic = await db.get_topic(chat_id, thread_id)
            if not topic:
                topic = {
                    "workspace_path": str(config.PROJECT_DIR),
                    "model": config.DEFAULT_MODEL,
                    "conversation_id": None,
                }

            status_msg = await context.bot.send_message(
                chat_id=chat_id,
                message_thread_id=send_thread_id,
                text="🚀 Siap, sedang mengeksekusi rencana pengerjaan...",
                parse_mode=ParseMode.MARKDOWN,
            )

            prompt = "Rencana telah disetujui. Tolong lanjutkan dan implementasikan seluruh perubahan sesuai dokumen rencana di atas."

            from ..tasks import QueueItem

            user_msg_id = query.message.message_id if query.message else None

            async def execute():
                await _process_agent_prompt(
                    context,
                    chat_id,
                    thread_id,
                    topic,
                    prompt,
                    status_msg.message_id,
                    user_message_id=user_msg_id,
                )

            item = QueueItem(prompt=prompt, execute_fn=execute)
            await task_registry.enqueue(thread_id, item)

        else:
            await _safe_edit_message_text(
                query,
                "✏️ *Siap, silakan beri catatan revisi atau masukanmu di sini ya!*",
                reply_markup=None,
            )
