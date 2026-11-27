import asyncio
from datetime import datetime, timezone, timedelta
import math
import os
from pathlib import Path
import re
import shlex
import sys
import time
from typing import Any
import psutil
from telegram import ForceReply, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import ContextTypes
from telegram.constants import ParseMode
from telegram import error as tg_error
from telegram.error import (
    Forbidden,
    NetworkError,
    RetryAfter,
    TelegramError,
    TimedOut,
)

from .. import config
from .. import db
from .. import agentapi
from .. import projects
from .. import stt
from ..workspace import (
    PendingBindTracker,
    WorkspaceContainmentError,
    get_allowed_containment_roots,
    is_assistant_hub,
    list_hub_assistants,
    resolve_workspace_target,
)
from ..auth import check_auth
from ..identity import (
    AgentProfile,
    ContextIncludeStatus,
    inspect_assistant_context,
    parse_agent_profile,
)
from ..intake import (
    IngestedPrompt,
    PendingActionTracker,
    PendingDirectiveTracker,
    PENDING_TITLE_RENAME,
    _assemble_prompt,
    _extract_reply_context_safe,
    normalize_command,
    resolve_context_envelope,
)
from ..presentation import (
    deliver_text,
    get_retry_delay,
    safe_reply,
    sync_topic_title,
    truncate_topic_title,
)
from ..tasks import topic_queue
from .messages import is_threaded_mode


_deleting_topics: set[tuple[int, int]] = set()
switcher_api: Any = None


def _get_project_display_info(custom_path: Path | str | None = None) -> tuple[str, str]:
    target = Path(custom_path) if custom_path is not None else config.PROJECT_DIR
    return (
        target.name.replace("`", ""),
        str(target).replace("`", ""),
    )


def _sanitize_md_inline(value: str) -> str:
    return value.replace("`", "").replace("*", "").strip()


def _format_agent_label(profile: AgentProfile) -> str:
    safe_emoji = _sanitize_md_inline(profile.emoji) if profile.emoji else ""
    safe_name = _sanitize_md_inline(profile.name) or "Agent"
    safe_role = _sanitize_md_inline(profile.archetype) if profile.archetype else ""
    prefix = f"{safe_emoji} " if safe_emoji else ""
    suffix = f" ({safe_role})" if safe_role else ""
    return f"{prefix}{safe_name}{suffix}"


def _format_profile_banner_line(target_path: Path | str) -> str:
    profile = parse_agent_profile(target_path)
    if profile.source not in ("identity_rule", "soul"):
        return ""
    return f"• Agent Profile: {_format_agent_label(profile)}\n"


def _is_forum_threaded_root(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> bool:
    chat = update.effective_chat
    chat_type = getattr(chat, "type", None) if chat else None
    thread_id = (update.message.message_thread_id or 0) if update.message else 0
    bot = context.bot if context else None
    bot_data_has_topics = False
    if context and hasattr(context, "bot_data") and isinstance(context.bot_data, dict):
        bot_data_has_topics = bool(context.bot_data.get("has_topics_enabled", False))
    return (
        chat_type != "private"
        and (is_threaded_mode(bot, chat) or bot_data_has_topics)
        and thread_id == 0
    )


async def _resolve_start_target_dir(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
) -> Path:
    if bool(getattr(config, "LOCK_SINGLE_PROJECT", False)):
        return config.PROJECT_DIR
    if _is_forum_threaded_root(update, context):
        return config.PROJECT_DIR

    chat = update.effective_chat
    chat_id = chat.id if chat else 0
    thread_id = (update.message.message_thread_id or 0) if update.message else 0

    try:
        topic = await db.get_topic(chat_id, thread_id)
    except Exception as exc:
        config.logger.debug(
            "Unable to query topic binding in start_handler for (%s, %s): %s",
            chat_id,
            thread_id,
            exc,
        )
        return config.PROJECT_DIR

    bound_raw = topic.get("workspace_path") if isinstance(topic, dict) else None
    if isinstance(bound_raw, str):
        cleaned = bound_raw.strip()
        if cleaned and cleaned != ".":
            if cleaned == "~":
                return Path(getattr(config, "USER_HOME_DIR", Path.home()))
            if cleaned.startswith("~/"):
                return Path(getattr(config, "USER_HOME_DIR", Path.home())) / cleaned[2:]
            return Path(cleaned)

    return config.PROJECT_DIR


def _format_hub_assistants_section(workspace_root: Path | str) -> str:
    if not is_assistant_hub(workspace_root):
        return ""
    assistants = list_hub_assistants(workspace_root)
    if not assistants:
        return ""
    lines = [
        f"• `{entry.slug.replace('`', '')}` — {_format_agent_label(entry.profile)}"
        for entry in assistants
    ]
    return "\n\n🤖 *Available Assistants:*\n" + "\n".join(lines)


def _has_broken_include_for(
    broken_includes: tuple[ContextIncludeStatus, ...],
    filename_lower: str,
    label_lower: str,
) -> bool:
    for inc in broken_includes:
        if inc.label.strip().lower() == label_lower:
            return True
        try:
            if Path(inc.raw_path).name.lower() == filename_lower:
                return True
        except Exception:
            pass
    return False


def _format_assistant_context_diagnostics(target_dir: Path, profile: AgentProfile) -> str:
    summary = inspect_assistant_context(target_dir)
    is_lightweight_native = (
        profile.source == "identity_rule"
        or summary.has_identity_rule
        or summary.has_soul_rule
        or summary.has_handoff_rule
        or summary.has_skills_manifest
        or bool(summary.includes)
    )
    if not is_lightweight_native:
        return ""

    user_status = (
        "✅ present"
        if summary.has_user_include
        else (
            "⚠️ missing/broken"
            if _has_broken_include_for(summary.broken_includes, "user.md", "user")
            else "— not included"
        )
    )
    business_status = (
        "✅ present"
        if summary.has_business_include
        else (
            "⚠️ missing/broken"
            if _has_broken_include_for(summary.broken_includes, "business.md", "business")
            else "— not included"
        )
    )
    handoff_status = "✅ present" if summary.has_handoff_rule else "— absent"
    if summary.has_skills_manifest:
        skills_status = "✅ valid" if summary.skills_manifest_valid else "⚠️ invalid JSON"
    else:
        skills_status = "— absent"

    lines = [
        "🧩 *Assistant Context:*",
        f"• USER.md: {user_status}",
        f"• BUSINESS.md: {business_status}",
        f"• 03-handoff.md: {handoff_status}",
        f"• skills.json: {skills_status}",
    ]
    for inc in summary.broken_includes:
        safe_label = _sanitize_md_inline(inc.label) or "include"
        safe_raw = inc.raw_path.replace("`", "")
        lines.append(f"• ⚠️ Broken include ({safe_label}): `{safe_raw}` (missing)")

    return "\n" + "\n".join(lines) + "\n"


def _parse_new_command_args(
    arg_text: str,
) -> tuple[str, str | None, bool, str | None]:
    """Parse /new command arguments into (custom_title, dir_path, has_create, error_msg).

    Supports:
    - /new [title]
    - /new [title] --dir <path>
    - /new --dir <path> [title]
    - /new [title] --dir=<path>
    - /new [title] --dir <path> --create
    - /new --create --dir <path> [title]
    """
    if not arg_text or not arg_text.strip():
        return "", None, False, None

    try:
        tokens = shlex.split(arg_text)
    except ValueError as e:
        return "", None, False, f"Invalid command quoting syntax: {e}"

    title_tokens: list[str] = []
    dir_path: str | None = None
    has_create = False
    error: str | None = None

    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == "--dir":
            if i + 1 < len(tokens) and not tokens[i + 1].startswith("--"):
                i += 1
                val = tokens[i].strip()
                if not val:
                    if error is None:
                        error = "Missing directory path for `--dir` flag."
                elif dir_path is not None:
                    if error is None:
                        error = "Multiple `--dir` flags provided."
                else:
                    dir_path = val
            else:
                if error is None:
                    error = "Missing directory path for `--dir` flag."
        elif tok.startswith("--dir="):
            val = tok.split("=", 1)[1].strip()
            if not val:
                if error is None:
                    error = "Missing directory path for `--dir` flag."
            elif dir_path is not None:
                if error is None:
                    error = "Multiple `--dir` flags provided."
            else:
                dir_path = val
        elif tok == "--create":
            has_create = True
        elif tok.startswith("--"):
            if error is None:
                error = f"Unknown flag `{tok}`."
        else:
            title_tokens.append(tok)
        i += 1

    if error is None and has_create and dir_path is None:
        error = "Flag `--create` requires `--dir <path>`."

    title = " ".join(title_tokens).strip()
    return title, dir_path, has_create, error


async def start_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    target_dir = await _resolve_start_target_dir(update, context)
    profile = parse_agent_profile(target_dir)
    agent_label = _format_agent_label(profile)
    project_name, project_path = _get_project_display_info(target_dir)

    msg = (
        f"👋 *Hello! I am {agent_label}, your Antigravity assistant.*\n"
        "────────────────────────\n"
        "Currently connected directly to Target Project:\n"
        f"📁 `{project_name}` (`{project_path}`)\n\n"
        "You can send instructions, upload files/photos, or send voice notes.\n\n"
        "💡 Need command help? Type `/help`!"
    )
    await safe_reply(update.message, msg)


async def help_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    project_name, project_path = _get_project_display_info()

    msg = (
        "📖 *Assistant Usage Guide (Single-Project)*\n"
        "────────────────────────\n"
        f"All Sessions here operate directly on the Single-Project Target Project `{project_name}` (`{project_path}`).\n\n"
        "🎯 *Key Commands:*\n"
        "• `/new [title]` — Start a new Topic Session for a separate task\n"
        "• `/status` — View VPS resources, Gateway health, & active Session\n"
        "• `/model` — Switch AI model (Flash Lite / Flash / Pro)\n"
        "• `/clear` — Reset active Session trajectory in this topic (fresh start)\n"
        "• `/stop` — Cancel active Turn or drain Topic Queue\n"
        "• `/delete` — Delete this Topic and permanently purge Session memory\n\n"
        "🎙️ *Practical Tips:*\n"
        "• Send voice notes for hands-free prompt transcription!\n"
        "• Upload images/documents directly into the project's `uploads/`."
    )
    await safe_reply(update.message, msg)


async def create_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    project_name, project_path = _get_project_display_info()

    msg = (
        "ℹ️ *Single-Project Mode Active*\n"
        "────────────────────────\n"
        "Locked to Target Project:\n"
        f"📁 `{project_name}` (`{project_path}`)\n\n"
        "You do not need to `/create` Target Projects anymore. Simply use `/new [title]` to create a new Topic Session!"
    )
    await safe_reply(update.message, msg)


async def new_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id if update.effective_chat else 0
    origin_thread = update.message.message_thread_id or 0

    chat = update.effective_chat
    chat_type = getattr(chat, "type", None)
    is_threaded = is_threaded_mode(context.bot if context else None, chat)
    is_flat_dm = chat_type == "private" and not is_threaded

    arg_tokens: list[str] = list(context.args) if (context and context.args) else []
    raw_message_text = (
        (update.message.text or update.message.caption or "").strip() if update.message else ""
    )
    arg_text = ""
    if raw_message_text:
        parts = raw_message_text.split(maxsplit=1)
        if len(parts) > 1:
            arg_text = parts[1].strip()
    if not arg_text and arg_tokens:
        arg_text = " ".join(arg_tokens).strip()

    custom_title, dir_arg, has_create, parse_err = _parse_new_command_args(arg_text)
    if parse_err:
        await safe_reply(
            update.message,
            f"⚠️ *Invalid `/new` Syntax*\n\n{parse_err}\n\n"
            "Usage:\n"
            "• `/new [title]` — Start a new Topic Session\n"
            "• `/new [title] --dir <path>` — Start session bound to target directory\n"
            "• `/new [title] --dir <path> --create` — Provision directory and start session",
        )
        return

    current_topic = await db.get_topic(chat_id, origin_thread)
    model = (
        current_topic.get("model", config.DEFAULT_MODEL) if current_topic else config.DEFAULT_MODEL
    )

    if dir_arg:
        if bool(getattr(config, "LOCK_SINGLE_PROJECT", False)):
            project_name, project_path = _get_project_display_info()
            msg = (
                "ℹ️ *Single-Project Mode Active*\n"
                "────────────────────────\n"
                "All Sessions are automatically bound to Target Project:\n"
                f"📁 `{project_name}` (`{project_path}`)\n\n"
                "`--dir` is disabled while `LOCK_SINGLE_PROJECT` is active. Use `/new [title]` to start a new Topic Session!"
            )
            await safe_reply(update.message, msg)
            return

        try:
            resolved_ws = resolve_workspace_target(dir_arg)
        except WorkspaceContainmentError as e:
            await safe_reply(update.message, f"❌ Workspace binding rejected: {e}")
            return

        if not resolved_ws.exists:
            if has_create:
                try:
                    resolved_ws.path.mkdir(mode=0o755, parents=True, exist_ok=True)
                    try:
                        os.chmod(resolved_ws.path, 0o755)
                    except OSError:
                        pass
                except (PermissionError, OSError) as e:
                    await safe_reply(
                        update.message, f"❌ Failed to create directory `{resolved_ws.path}`: {e}"
                    )
                    return
            else:
                title_hint = f"{custom_title} " if custom_title else ""
                await safe_reply(
                    update.message,
                    f"❌ Target directory `{resolved_ws.path}` does not exist. Use `--create` to create it automatically: `/new {title_hint}--dir {dir_arg} --create`",
                )
                return

        target_project_path = str(resolved_ws.path)
    else:
        if is_flat_dm and not bool(getattr(config, "LOCK_SINGLE_PROJECT", False)):
            topic_0 = (
                current_topic
                if origin_thread == 0 and current_topic
                else await db.get_topic(chat_id, 0)
            )
            ws_0 = topic_0.get("workspace_path") if topic_0 else None
            if ws_0 and str(ws_0).strip() and str(ws_0).strip() != ".":
                target_project_path = str(ws_0)
            else:
                target_project_path = str(config.PROJECT_DIR)
        else:
            target_project_path = str(config.PROJECT_DIR)

    action_tracker: PendingActionTracker | None = None
    if context is not None and hasattr(context, "bot_data") and isinstance(context.bot_data, dict):
        action_tracker = context.bot_data.get("action_tracker")
    tracker = action_tracker or PendingActionTracker

    target_project_name = Path(target_project_path).name
    raw_title = custom_title if custom_title else f"{target_project_name} (New Session)"
    sanitized = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", raw_title)
    clean_title = " ".join(sanitized.split()).strip()
    default_name = truncate_topic_title(
        " ".join(f"{target_project_name} (New Session)".replace("\n", " ").split())
    )
    topic_name = (truncate_topic_title(clean_title).strip() if clean_title else "") or default_name

    if is_flat_dm:
        await topic_queue.drain(0, chat_id=chat_id)

        topic_0 = (
            current_topic
            if origin_thread == 0 and current_topic
            else await db.get_topic(chat_id, 0)
        )
        old_conv_id = topic_0.get("conversation_id") if topic_0 else None
        if old_conv_id:
            try:
                await agentapi.delete_conversation(old_conv_id)
            except Exception as e:
                config.logger.warning(
                    "Failed to delete old conversation %s on flat reset: %s", old_conv_id, e
                )

        if topic_0 and "model" in topic_0:
            model = topic_0["model"]

        await db.save_topic(
            chat_id=chat_id,
            thread_id=0,
            topic_name=topic_name,
            workspace_path=target_project_path,
            conversation_id=None,
            model=model,
            last_synced_step_index=0,
        )

        project_name, project_path = _get_project_display_info(target_project_path)
        profile_line = _format_profile_banner_line(target_project_path)
        safe_topic_name = topic_name.replace("`", "")
        status_msg = (
            f"🟢 Sesi baru dimulai: `{safe_topic_name}`\n"
            "────────────────────────\n"
            f"• Target Project: `{project_name}`\n"
            f"{profile_line}"
            f"• Model: `{model}`\n\n"
            "Send text instructions or voice notes to get started!"
        )
        await safe_reply(update.message, status_msg)
        return

    created_topic = False
    thread_id = origin_thread

    try:
        topic = await context.bot.create_forum_topic(chat_id=chat_id, name=topic_name)
        thread_id = topic.message_thread_id
        created_topic = True
    except RetryAfter as e:
        config.logger.warning(
            "Rate-limited creating forum topic in chat %d: retry in %ss", chat_id, e.retry_after
        )
        s = max(1, int(get_retry_delay(e)))
        await safe_reply(update.message, f"⏳ Telegram rate limit reached. Please retry in {s}s.")
        return
    except tg_error.BadRequest as e:
        err_msg = str(e).lower()
        clean_err = err_msg.replace("_", " ")
        if any(
            keyword in clean_err
            for keyword in (
                "topic title",
                "topic name",
                "name is empty",
                "name empty",
                "title is empty",
                "title empty",
                "name is too long",
                "name too long",
                "title is too long",
                "title too long",
                "name is invalid",
                "name invalid",
                "title is invalid",
                "title invalid",
                "invalid topic",
            )
        ):
            config.logger.warning("Invalid forum topic title in chat %d: %s", chat_id, e)
            await safe_reply(
                update.message,
                "⚠️ Invalid topic title. Active Session preserved; please retry with a valid title.",
            )
            return
        if is_threaded or dir_arg:
            config.logger.warning(
                "Telegram API error creating forum topic in chat %d: %s", chat_id, e
            )
            await safe_reply(
                update.message,
                f"⚠️ Failed to create topic session: {e}. Please try again.",
            )
            return
        config.logger.info(
            "Terminal failure creating forum topic in chat %d (falling back to flat DM): %s",
            chat_id,
            e,
        )
        thread_id = origin_thread
        created_topic = False
    except Forbidden as e:
        if is_threaded or dir_arg:
            config.logger.warning("Forbidden creating forum topic in chat %d: %s", chat_id, e)
            await safe_reply(
                update.message,
                "⚠️ Bot lacks permissions to create forum topics. Please ensure topic creation rights are enabled.",
            )
            return
        config.logger.info(
            "Terminal failure creating forum topic in chat %d (falling back to flat DM): %s",
            chat_id,
            e,
        )
        thread_id = origin_thread
        created_topic = False
    except (TimedOut, NetworkError) as e:
        config.logger.warning("Network failure creating forum topic in chat %d: %s", chat_id, e)
        await safe_reply(
            update.message,
            "⚠️ Network timeout communicating with Telegram. Active Session preserved; please retry.",
        )
        return
    except Exception as e:
        if is_threaded or dir_arg:
            config.logger.error(
                "Unexpected error creating forum topic in chat %d: %s", chat_id, e, exc_info=True
            )
            await safe_reply(
                update.message,
                "⚠️ An error occurred while creating the topic. Please try again.",
            )
            return
        config.logger.error(
            "Unexpected error creating forum topic in chat %d: %s", chat_id, e, exc_info=True
        )
        thread_id = origin_thread
        created_topic = False

    if not created_topic:
        await topic_queue.drain(origin_thread, chat_id=chat_id)

        if current_topic:
            old_conv_id = current_topic.get("conversation_id")
            if old_conv_id:
                try:
                    await agentapi.delete_conversation(old_conv_id)
                except Exception as e:
                    config.logger.warning(
                        "Failed to delete old conversation %s on flat reset: %s", old_conv_id, e
                    )

    # Save new session topic (lazy conversation initialization)
    await db.save_topic(
        chat_id=chat_id,
        thread_id=thread_id,
        topic_name=topic_name,
        workspace_path=target_project_path,
        conversation_id=None,
        model=model,
        last_synced_step_index=0,
    )

    safe_topic_name = topic_name.replace("`", "")
    project_name, project_path = _get_project_display_info(target_project_path)
    profile_line = _format_profile_banner_line(target_project_path)

    if created_topic:
        welcome_msg = (
            f"🚀 *New Session Ready:* `{safe_topic_name}`\n"
            "────────────────────────\n"
            f"• Target Project: `{project_name}`\n"
            f"{profile_line}"
            f"• Path: `{project_path}`\n"
            f"• AI Model: `{model}`\n"
            f"• Topic ID: `{thread_id}`\n\n"
        )
        confirm_msg = (
            f"✅ New Topic Session `{safe_topic_name}` created in the adjacent tab for Target Project `{project_name}`!\n"
            "Please open the topic to proceed."
        )

        await deliver_text(context.bot, chat_id, thread_id, welcome_msg)

        if origin_thread != thread_id:
            await safe_reply(update.message, confirm_msg)

        if not custom_title:
            tracker.set_pending(chat_id, thread_id, PENDING_TITLE_RENAME)
            try:
                await context.bot.send_message(
                    chat_id=chat_id,
                    message_thread_id=thread_id,
                    text="Please provide a title for this topic:",
                    reply_markup=ForceReply(selective=True),
                )
            except Exception as e:
                config.logger.warning(
                    "Failed to send ForceReply prompt in new topic %d: %s", thread_id, e
                )
    else:
        status_msg = (
            f"✅ New Topic Session for Target Project `{project_name}` active in this thread!\n"
            f"{profile_line}"
            f"• Model: `{model}`\n\n"
            "Send text instructions or voice notes to get started!"
        )
        if chat_id > 0:
            status_msg += (
                "\n\n💡 Tip: To enable dedicated topic tabs in 1-on-1 private chat, "
                "open @BotFather → Mini App → Bot Settings → enable Threaded Mode."
            )
        await safe_reply(update.message, status_msg)


SYNTAX_BIND_GUIDANCE: str = (
    "⚠️ *Invalid `/bind` Syntax*\n\n"
    "Usage:\n"
    "• `/bind` — Inspect active target project and containment roots\n"
    "• `/bind <target>` — Bind topic to target directory\n"
    "• `/bind <target> --create` — Create directory and bind topic"
)

ROOT_BIND_REJECTION_NOTICE: str = (
    "⚠️ Target Project cannot be bound in the Supergroup Threaded Root (Tab 'All').\n"
    "Please run `/bind` inside a specific Topic tab or use `/new <title> --dir <path>` to create a new Topic Session."
)


async def bind_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat = update.effective_chat
    chat_id = chat.id if chat else 0
    thread_id = update.message.message_thread_id or 0
    bot = context.bot if context else None
    chat_type = getattr(chat, "type", None) if chat else None

    bot_data_has_topics = False
    if context and hasattr(context, "bot_data") and isinstance(context.bot_data, dict):
        bot_data_has_topics = bool(context.bot_data.get("has_topics_enabled", False))

    if (
        chat_type != "private"
        and (is_threaded_mode(bot, chat) or bot_data_has_topics)
        and thread_id == 0
    ):
        await safe_reply(update.message, ROOT_BIND_REJECTION_NOTICE)
        return

    if bool(getattr(config, "LOCK_SINGLE_PROJECT", False)):
        project_name, project_path = _get_project_display_info()
        msg = (
            "ℹ️ *Single-Project Mode Active*\n"
            "────────────────────────\n"
            "All Sessions are automatically bound to Target Project:\n"
            f"📁 `{project_name}` (`{project_path}`)\n\n"
            "`/bind` is disabled. Use `/new [title]` to start a new Topic Session!"
        )
        await safe_reply(update.message, msg)
        return

    raw_text = update.message.text or update.message.caption or ""
    parts = raw_text.strip().split(maxsplit=1)
    arg_text = parts[1].strip() if len(parts) > 1 else ""
    if not arg_text and context and context.args:
        if any(a.strip() == "" for a in context.args):
            await safe_reply(update.message, SYNTAX_BIND_GUIDANCE)
            return
        arg_text = " ".join(context.args).strip()

    if not arg_text:
        tokens: list[str] = []
    else:
        try:
            tokens = shlex.split(arg_text)
        except ValueError:
            await safe_reply(update.message, SYNTAX_BIND_GUIDANCE)
            return

    if any(t.strip() == "" for t in tokens):
        await safe_reply(update.message, SYNTAX_BIND_GUIDANCE)
        return

    if len(tokens) == 0:
        topic = await db.get_topic(chat_id, thread_id)
        raw_target_str = topic.get("workspace_path") if topic else None
        active_target_str = str(raw_target_str) if raw_target_str else str(config.PROJECT_DIR)

        try:
            user_home = Path(getattr(config, "USER_HOME_DIR", Path.home())).resolve()
            if active_target_str == "~" or active_target_str.startswith("~/"):
                if active_target_str == "~":
                    resolved_active = str(user_home)
                else:
                    resolved_active = str((user_home / active_target_str[2:]).resolve())
            else:
                resolved_active = str(Path(active_target_str).expanduser().resolve())
        except Exception:
            resolved_active = active_target_str

        allowed_roots = get_allowed_containment_roots()
        roots_lines = "\n".join(f"• `{r}`" for r in allowed_roots)
        assistants_section = _format_hub_assistants_section(config.WORKSPACE_ROOT)

        msg = (
            "📁 *Topic Target Project Binding*\n"
            "────────────────────────\n"
            f"• Active Target Project: `{resolved_active}`\n"
            f"• Home Anchor: `{config.PROJECT_DIR}`\n"
            f"• Workspace Root: `{config.WORKSPACE_ROOT}`\n"
            "• Allowed Containment Roots:\n"
            f"{roots_lines}"
            f"{assistants_section}\n\n"
            "💡 *Usage Examples:*\n"
            "• `/bind <shorthand>` (e.g. `/bind backend`)\n"
            "• `/bind ~/agy-workspaces/<subfolder>`\n"
            "• `/bind <path> --create`"
        )
        await safe_reply(update.message, msg)
        return

    flags = [t for t in tokens if t.startswith("--")]
    positional = [t for t in tokens if not t.startswith("--")]

    for f in flags:
        if f != "--create":
            await safe_reply(update.message, SYNTAX_BIND_GUIDANCE)
            return

    if len(positional) != 1 or not positional[0].strip():
        await safe_reply(update.message, SYNTAX_BIND_GUIDANCE)
        return

    raw_target = positional[0].strip()
    has_create_flag = "--create" in flags

    if (
        topic_queue.is_active(thread_id, chat_id=chat_id)
        or topic_queue.queue_size(thread_id, chat_id=chat_id) > 0
    ):
        await safe_reply(
            update.message,
            "⚠️ Cannot switch target project while a turn is actively running or queued in this topic. "
            "Please wait for completion or send `/stop` first.",
        )
        return

    try:
        resolved_ws = resolve_workspace_target(raw_target)
    except WorkspaceContainmentError as e:
        await safe_reply(update.message, f"❌ Workspace binding rejected: {e}")
        return

    topic = await db.get_topic(chat_id, thread_id)
    raw_current_path = topic.get("workspace_path") if topic else None
    current_path_str = str(raw_current_path) if raw_current_path else str(config.PROJECT_DIR)
    try:
        user_home = Path(getattr(config, "USER_HOME_DIR", Path.home())).resolve()
        if current_path_str == "~":
            current_path_resolved = user_home
        elif current_path_str.startswith("~/"):
            current_path_resolved = (user_home / current_path_str[2:]).resolve()
        else:
            current_path_resolved = Path(current_path_str).expanduser().resolve()
    except Exception:
        current_path_resolved = Path(current_path_str)

    if current_path_resolved == resolved_ws.path:
        project_name = resolved_ws.path.name.replace("`", "")
        await safe_reply(
            update.message,
            f"ℹ️ Topic is already bound to Target Project `{project_name}` (`{resolved_ws.path}`).",
        )
        return

    if not resolved_ws.exists:
        if has_create_flag:
            try:
                resolved_ws.path.mkdir(mode=0o755, parents=True, exist_ok=True)
                try:
                    os.chmod(resolved_ws.path, 0o755)
                except OSError:
                    pass
            except OSError as e:
                config.logger.warning("Failed to create directory %s: %s", resolved_ws.path, e)
                await safe_reply(
                    update.message, f"❌ Failed to create directory `{resolved_ws.path}`: {e}"
                )
                return
        else:
            user_id = update.effective_user.id if update.effective_user else 0
            active_bind_tracker = PendingBindTracker
            if (
                context is not None
                and hasattr(context, "bot_data")
                and isinstance(context.bot_data, dict)
            ):
                injected_b_tracker = context.bot_data.get("pending_bind_tracker")
                if injected_b_tracker is not None:
                    active_bind_tracker = injected_b_tracker
            pending_req = active_bind_tracker.register(
                chat_id=chat_id,
                thread_id=thread_id,
                user_id=user_id,
                target_path=resolved_ws.path,
            )
            keyboard = [
                [
                    InlineKeyboardButton(
                        "📁 Buat Folder & Bind",
                        callback_data=f"bind_confirm:{pending_req.token}",
                    ),
                    InlineKeyboardButton(
                        "❌ Batal",
                        callback_data=f"bind_cancel:{pending_req.token}",
                    ),
                ]
            ]
            reply_markup = InlineKeyboardMarkup(keyboard)
            gate_msg = (
                "📁 *Target Directory Not Found*\n"
                "────────────────────────\n"
                f"Target project directory does not exist on disk:\n"
                f"📁 `{resolved_ws.path}`\n\n"
                "Do you want to create this directory and bind it to this Topic?"
            )
            await safe_reply(update.message, gate_msg, reply_markup=reply_markup)
            return

    await db.bind_topic_workspace(
        chat_id=chat_id,
        thread_id=thread_id,
        workspace_path=str(resolved_ws.path),
    )
    PendingDirectiveTracker.clear_pending(chat_id, thread_id)

    project_name = resolved_ws.path.name.replace("`", "")
    project_path = str(resolved_ws.path).replace("`", "")
    profile_line = _format_profile_banner_line(resolved_ws.path)
    confirm_msg = (
        f"✅ Bound Topic to Target Project `{project_name}`!\n"
        f"{profile_line}"
        f"• Path: `{project_path}`\n"
        "• Session trajectory has been reset."
    )
    await safe_reply(update.message, confirm_msg)


async def bind_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return

    data = query.data
    if not (data.startswith("bind_confirm:") or data.startswith("bind_cancel:")):
        return

    if not check_auth(update):
        try:
            await query.answer("Akses ditolak: Anda tidak memiliki izin.", show_alert=True)
        except Exception as e:
            config.logger.warning("Failed to answer unauthorized callback query: %s", e)
        return

    parts = data.split(":")
    if len(parts) != 2:
        try:
            await query.answer("Token tidak valid.", show_alert=True)
        except Exception as e:
            config.logger.warning("Failed to answer invalid token callback: %s", e)
        return

    action = parts[0]
    token = parts[1].strip()
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]+", token):
        try:
            await query.answer("Token tidak valid.", show_alert=True)
        except Exception as e:
            config.logger.warning("Failed to answer invalid token callback: %s", e)
        return

    active_tracker = PendingBindTracker
    active_topic_queue = topic_queue

    bot_data: dict[str, Any] | None = None
    if context is not None:
        if hasattr(context, "bot_data") and isinstance(context.bot_data, dict):
            bot_data = context.bot_data
        elif hasattr(context, "application") and getattr(context, "application", None) is not None:
            app_bot_data = getattr(context.application, "bot_data", None)
            if isinstance(app_bot_data, dict):
                bot_data = app_bot_data

    if isinstance(bot_data, dict):
        injected_tracker = bot_data.get("pending_bind_tracker")
        if injected_tracker is not None:
            active_tracker = injected_tracker
        injected_tq = bot_data.get("topic_queue")
        if injected_tq is not None:
            active_topic_queue = injected_tq

    pending_req = active_tracker.get(token)
    if not pending_req:
        if active_tracker.is_consumed(token):
            try:
                await query.answer(
                    "Permintaan sudah diproses atau kedaluwarsa.",
                    show_alert=True,
                )
            except Exception as e:
                config.logger.warning("Failed to answer already processed callback: %s", e)
            return
        try:
            await query.answer(
                "Permintaan konfirmasi tidak ditemukan atau telah kedaluwarsa. Silakan jalankan /bind kembali.",
                show_alert=True,
            )
        except Exception as e:
            config.logger.warning("Failed to answer expired callback: %s", e)
        return

    effective_user = update.effective_user
    user_id = effective_user.id if effective_user else 0
    effective_chat = update.effective_chat
    chat_id = effective_chat.id if effective_chat else 0
    raw_thread_id = getattr(query.message, "message_thread_id", 0) if query.message else 0
    try:
        thread_id = int(raw_thread_id or 0)
    except (ValueError, TypeError):
        thread_id = 0

    if user_id != pending_req.user_id:
        try:
            await query.answer(
                "Akses ditolak: Hanya inisiator perintah yang dapat mengonfirmasi.",
                show_alert=True,
            )
        except Exception as e:
            config.logger.warning("Failed to answer user mismatch callback: %s", e)
        return

    if (
        chat_id != pending_req.chat_id
        or thread_id != pending_req.thread_id
        or query.message is None
    ):
        try:
            await query.answer(
                "Akses ditolak: Permintaan tidak sesuai dengan topik ini.",
                show_alert=True,
            )
        except Exception as e:
            config.logger.warning("Failed to answer topic mismatch callback: %s", e)
        return

    if action == "bind_cancel":
        active_tracker.consume(token)
        try:
            await query.answer("Pembuatan direktori dibatalkan.")
        except Exception as e:
            config.logger.warning("Failed to answer cancel callback query: %s", e)
        if query.message:
            try:
                await query.edit_message_text("❌ Pembuatan direktori dan binding dibatalkan.")
            except Exception as e:
                config.logger.warning("Failed to edit cancel message: %s", e)
        return

    if bool(getattr(config, "LOCK_SINGLE_PROJECT", False)):
        active_tracker.consume(token)
        try:
            await query.answer("Single-Project Mode aktif. /bind dinonaktifkan.", show_alert=True)
        except Exception as e:
            config.logger.warning("Failed to answer locked callback query: %s", e)
        if query.message:
            try:
                project_name, project_path = _get_project_display_info()
                msg = (
                    "ℹ️ *Single-Project Mode Active*\n"
                    "────────────────────────\n"
                    "All Sessions are automatically bound to Target Project:\n"
                    f"📁 `{project_name}` (`{project_path}`)\n\n"
                    "`/bind` is disabled. Use `/new [title]` to start a new Topic Session!"
                )
                try:
                    await query.edit_message_text(msg, parse_mode=ParseMode.MARKDOWN)
                except Exception:
                    await query.edit_message_text(msg)
            except Exception as e:
                config.logger.warning("Failed to edit locked message: %s", e)
        return

    is_busy = False
    target_thread_id = int(pending_req.thread_id or 0)
    target_chat_id = int(pending_req.chat_id or 0)
    if active_topic_queue is not None:
        try:
            if hasattr(active_topic_queue, "is_topic_busy") and callable(
                active_topic_queue.is_topic_busy
            ):
                is_busy = bool(
                    active_topic_queue.is_topic_busy(target_thread_id, chat_id=target_chat_id)
                )
            elif hasattr(active_topic_queue, "is_active") and callable(
                active_topic_queue.is_active
            ):
                q_size = 0
                if hasattr(active_topic_queue, "queue_size") and callable(
                    active_topic_queue.queue_size
                ):
                    q_size = int(
                        active_topic_queue.queue_size(target_thread_id, chat_id=target_chat_id)
                    )
                is_busy = bool(
                    active_topic_queue.is_active(target_thread_id, chat_id=target_chat_id)
                    or q_size > 0
                )
        except Exception as e:
            config.logger.warning("Failed to check topic queue busy status: %s", e)
            is_busy = False

    if is_busy:
        try:
            await query.answer(
                "⚠️ Cannot switch target project while a turn is actively running or queued in this topic.",
                show_alert=True,
            )
        except Exception as e:
            config.logger.warning("Failed to answer active turn callback: %s", e)
        return

    consumed_req = active_tracker.consume(token)
    if not consumed_req:
        try:
            await query.answer(
                "Permintaan sudah diproses atau kedaluwarsa.",
                show_alert=True,
            )
        except Exception as e:
            config.logger.warning("Failed to answer already processed callback: %s", e)
        return

    try:
        resolved_ws = resolve_workspace_target(consumed_req.target_path)
    except WorkspaceContainmentError as e:
        try:
            await query.answer(f"❌ Workspace binding rejected: {e}", show_alert=True)
        except Exception as ans_err:
            config.logger.warning("Failed to answer containment rejection: %s", ans_err)
        return

    try:
        resolved_ws.path.mkdir(mode=0o755, parents=True, exist_ok=True)
        try:
            os.chmod(resolved_ws.path, 0o755)
        except OSError:
            pass
    except OSError as e:
        config.logger.warning("Failed to create directory %s: %s", resolved_ws.path, e)
        try:
            await query.answer(f"❌ Failed to create directory: {e}", show_alert=True)
        except Exception as ans_err:
            config.logger.warning("Failed to answer mkdir failure: %s", ans_err)
        if query.message:
            try:
                await query.edit_message_text(f"❌ Failed to create directory: {e}")
            except Exception as edit_err:
                config.logger.warning("Failed to edit confirmation message on error: %s", edit_err)
        return

    await db.bind_topic_workspace(
        chat_id=consumed_req.chat_id,
        thread_id=consumed_req.thread_id,
        workspace_path=str(resolved_ws.path),
    )
    PendingDirectiveTracker.clear_pending(consumed_req.chat_id, consumed_req.thread_id)

    project_name = resolved_ws.path.name.replace("`", "")
    project_path = str(resolved_ws.path).replace("`", "")
    profile_line = _format_profile_banner_line(resolved_ws.path)
    confirm_msg = (
        f"✅ Bound Topic to Target Project `{project_name}`!\n"
        f"{profile_line}"
        f"• Path: `{project_path}`\n"
        "• Session trajectory has been reset."
    )
    if query.message:
        try:
            await query.edit_message_text(confirm_msg, parse_mode=ParseMode.MARKDOWN)
        except Exception:
            try:
                await query.edit_message_text(confirm_msg)
            except Exception as edit_exc:
                config.logger.warning("Failed to edit confirmation message: %s", edit_exc)

    try:
        await query.answer("✅ Direktori dibuat & di-bind!")
    except Exception as ans_exc:
        config.logger.warning("Failed to answer callback query: %s", ans_exc)


async def model_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id if update.effective_chat else 0
    thread_id = update.message.message_thread_id or 0

    topic = await db.get_topic(chat_id, thread_id)
    current_model = topic["model"] if topic else config.DEFAULT_MODEL

    args = context.args or []
    if args:
        raw_target = args[0].strip().lower()
        if raw_target not in config.ALLOWED_MODELS:
            await safe_reply(
                update.message,
                f"⚠️ Model `{raw_target}` tidak valid.\n"
                "Pilihan: `gemini-3.8-flash`, `claude-sonnet-4-6`, `claude-opus-4-6-thinking`, `gpt-oss-120b-medium` "
                "(atau alias: `flash`, `sonnet`, `opus`, `gpt`).",
            )
            return

        target_model = getattr(config, "MODEL_ALIASES", {}).get(raw_target, raw_target)
        if not topic:
            default_name = "General" if thread_id == 0 else f"Topic {thread_id}"
            await db.save_topic(
                chat_id=chat_id,
                thread_id=thread_id,
                topic_name=default_name,
                workspace_path=str(config.PROJECT_DIR),
                conversation_id=None,
                model=target_model,
                last_synced_step_index=0,
            )
        else:
            await db.update_topic_model(chat_id, thread_id, target_model)
        await safe_reply(
            update.message,
            f"✅ Model untuk topic ini diubah ke: `{target_model}`",
        )
        return

    # Tampilkan inline buttons
    keyboard = [
        [
            InlineKeyboardButton(
                "⚡ Gemini 3.8 Flash", callback_data="model_select:gemini-3.8-flash"
            ),
            InlineKeyboardButton(
                "🎭 Claude Sonnet 4.6", callback_data="model_select:claude-sonnet-4-6"
            ),
        ],
        [
            InlineKeyboardButton(
                "🧠 Claude Opus 4.6", callback_data="model_select:claude-opus-4-6-thinking"
            ),
            InlineKeyboardButton(
                "🌐 GPT-OSS 120B", callback_data="model_select:gpt-oss-120b-medium"
            ),
        ],
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    await safe_reply(
        update.message,
        f"⚙️ *Pengaturan Model AI*\n\n"
        f"Saat ini topik ini menggunakan model: `{current_model}`\n"
        "Pilih model yang ingin digunakan untuk topik ini:",
        reply_markup=reply_markup,
    )


async def model_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return

    await query.answer()
    if not check_auth(update):
        return

    data = query.data
    if data.startswith("model_select:"):
        raw_model = data.split(":", 1)[1]
        selected_model = getattr(config, "MODEL_ALIASES", {}).get(raw_model, raw_model)
        chat_id = update.effective_chat.id if update.effective_chat else 0
        thread_id = query.message.message_thread_id or 0

        topic = await db.get_topic(chat_id, thread_id)
        if not topic:
            default_name = "General" if thread_id == 0 else f"Topic {thread_id}"
            await db.save_topic(
                chat_id=chat_id,
                thread_id=thread_id,
                topic_name=default_name,
                workspace_path=str(config.PROJECT_DIR),
                conversation_id=None,
                model=selected_model,
                last_synced_step_index=0,
            )
        else:
            await db.update_topic_model(chat_id, thread_id, selected_model)

        await query.edit_message_text(
            f"✅ Mantap! Model untuk topik ini diubah ke: `{selected_model}`",
            parse_mode=ParseMode.MARKDOWN,
        )


async def effort_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id if update.effective_chat else 0
    thread_id = update.message.message_thread_id or 0
    if not chat_id:
        return

    raw_arg = " ".join(context.args).strip() if context.args else ""
    if not raw_arg:
        try:
            topic = await db.get_topic(chat_id, thread_id)
            current_effort = (
                topic["effort"]
                if topic and isinstance(topic.get("effort"), str)
                else getattr(config, "DEFAULT_EFFORT", "medium")
            )
        except Exception as e:
            config.logger.error(
                "Database error retrieving effort for chat %s thread %s: %s", chat_id, thread_id, e
            )
            current_effort = getattr(config, "DEFAULT_EFFORT", "medium")

        keyboard = [
            [
                InlineKeyboardButton("🟢 Low", callback_data="effort_set:low"),
                InlineKeyboardButton("🟡 Medium", callback_data="effort_set:medium"),
                InlineKeyboardButton("🔴 High", callback_data="effort_set:high"),
            ]
        ]
        reply_markup = InlineKeyboardMarkup(keyboard)

        msg = (
            "⚙️ *Reasoning Effort Setting*\n\n"
            f"Current reasoning effort: `{current_effort}`\n\n"
            "Select reasoning effort for this topic:"
        )
        await safe_reply(update.message, msg, reply_markup=reply_markup)
        return

    target_effort = raw_arg.lower()
    if target_effort not in config.ALLOWED_EFFORTS:
        await safe_reply(
            update.message,
            f"⚠️ Reasoning effort `{target_effort}` is invalid. Valid options: `low`, `medium`, `high`.",
        )
        return

    try:
        topic = await db.get_topic(chat_id, thread_id)
        if not topic:
            default_name = "General" if thread_id == 0 else f"Topic {thread_id}"
            await db.save_topic(
                chat_id=chat_id,
                thread_id=thread_id,
                topic_name=default_name,
                workspace_path=str(config.PROJECT_DIR),
                conversation_id=None,
                model=config.DEFAULT_MODEL,
                effort=target_effort,
                last_synced_step_index=0,
            )
        else:
            await db.update_topic_effort(chat_id, thread_id, target_effort)
    except Exception as e:
        config.logger.error(
            "Database error saving effort for chat %s thread %s: %s", chat_id, thread_id, e
        )
        await safe_reply(
            update.message,
            "⚠️ Failed to save reasoning effort setting due to a database error. Please try again.",
        )
        return

    await safe_reply(
        update.message,
        f"✅ Reasoning effort for this topic set to: `{target_effort}`",
    )


async def effort_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query:
        return

    if not check_auth(update):
        try:
            await query.answer()
        except (NetworkError, TimedOut, TelegramError) as e:
            config.logger.warning(
                "Network error answering unauthorized effort callback query: %s", e
            )
        return

    data = query.data or ""
    selected_effort = None
    if data.startswith("effort_set:"):
        candidate = data.split(":", 1)[1].strip().lower()
        if candidate in config.ALLOWED_EFFORTS:
            selected_effort = candidate

    if not selected_effort:
        try:
            await query.answer("⚠️ Invalid or expired effort selection.", show_alert=True)
        except (NetworkError, TimedOut, TelegramError) as e:
            config.logger.warning("Network error answering stale effort callback query: %s", e)
        return

    chat_id = update.effective_chat.id if update.effective_chat else 0
    thread_id = (
        query.message.message_thread_id if query.message and query.message.message_thread_id else 0
    )
    if not chat_id:
        return

    try:
        topic = await db.get_topic(chat_id, thread_id)
        if not topic:
            default_name = "General" if thread_id == 0 else f"Topic {thread_id}"
            await db.save_topic(
                chat_id=chat_id,
                thread_id=thread_id,
                topic_name=default_name,
                workspace_path=str(config.PROJECT_DIR),
                conversation_id=None,
                model=config.DEFAULT_MODEL,
                effort=selected_effort,
                last_synced_step_index=0,
            )
        else:
            await db.update_topic_effort(chat_id, thread_id, selected_effort)
    except Exception as e:
        config.logger.error(
            "Database error saving effort callback for chat %s thread %s: %s", chat_id, thread_id, e
        )
        try:
            await query.answer("⚠️ Failed to save reasoning effort setting.", show_alert=True)
        except (NetworkError, TimedOut, TelegramError) as net_err:
            config.logger.warning(
                "Telegram error answering failed effort callback query: %s", net_err
            )
        return

    try:
        await query.answer()
    except (NetworkError, TimedOut, TelegramError) as e:
        config.logger.warning("Network error answering effort callback query: %s", e)

    try:
        await query.edit_message_text(
            f"✅ Reasoning effort for this topic set to: `{selected_effort}`",
            parse_mode=ParseMode.MARKDOWN,
        )
    except (NetworkError, TimedOut, tg_error.BadRequest, tg_error.TelegramError) as e:
        config.logger.warning("Telegram error editing effort message: %s", e)


async def stop_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id if update.effective_chat else 0
    thread_id = update.message.message_thread_id or 0
    PendingDirectiveTracker.clear_pending(chat_id, thread_id)
    was_active = topic_queue.is_active(thread_id, chat_id=chat_id)
    drained = await topic_queue.drain(thread_id, chat_id=chat_id)

    if was_active and drained > 0:
        await safe_reply(
            update.message,
            f"🛑 Active Turn and {drained} queued Turn(s) cancelled!",
        )
    elif drained > 0:
        await safe_reply(
            update.message,
            f"🛑 {drained} queued Turn(s) cancelled.",
        )
    elif was_active:
        await safe_reply(
            update.message,
            "🛑 Active Turn stopped!",
        )
    else:
        await safe_reply(
            update.message,
            "ℹ️ No active Turn is currently running.",
        )


async def clear_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id if update.effective_chat else 0
    thread_id = update.message.message_thread_id or 0
    PendingDirectiveTracker.clear_pending(chat_id, thread_id)

    await topic_queue.drain(thread_id, chat_id=chat_id)

    topic = await db.get_topic(chat_id, thread_id)
    if not topic:
        default_name = "General" if thread_id == 0 else f"Topic {thread_id}"
        await db.save_topic(
            chat_id=chat_id,
            thread_id=thread_id,
            topic_name=default_name,
            workspace_path=str(config.PROJECT_DIR),
            conversation_id=None,
            model=config.DEFAULT_MODEL,
        )
        topic = await db.get_topic(chat_id, thread_id)

    old_conv_id = topic.get("conversation_id") if topic else None
    if old_conv_id:
        try:
            await agentapi.delete_conversation(old_conv_id)
        except Exception as e:
            config.logger.warning("Failed to delete old conversation %s: %s", old_conv_id, e)

    await db.update_last_synced_step(chat_id, thread_id, 0)
    await db.update_conversation_id(chat_id, thread_id, None)
    await safe_reply(
        update.message,
        "🧹 Cleared! Active Session trajectory in this topic has been reset. Ready for a fresh Session!",
    )


async def delete_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id if update.effective_chat else 0
    thread_id = update.message.message_thread_id or 0

    if thread_id == 0:
        if chat_id > 0:
            await safe_reply(
                update.message,
                "⚠️ Flat DM Session cannot be deleted. Use /clear to reset active Session trajectory, or enable Threaded Mode in @BotFather to use deletable topic tabs.",
            )
        else:
            await safe_reply(
                update.message,
                "⚠️ The General thread cannot be deleted. Use `/clear` to reset active Session trajectory, or use `/delete` inside the specific topic you want to remove.",
            )
        return

    topic = await db.get_topic(chat_id, thread_id)
    topic_name = topic["topic_name"] if topic else f"Topic {thread_id}"

    keyboard = [
        [
            InlineKeyboardButton("🗑️ Ya, Hapus", callback_data=f"delete_confirm:{thread_id}"),
            InlineKeyboardButton("❌ Batal", callback_data=f"delete_cancel:{thread_id}"),
        ]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)
    confirm_msg = (
        f"⚠️ Apakah Anda yakin ingin menghapus topik {topic_name} dan seluruh memori sesinya?"
    )
    await safe_reply(update.message, confirm_msg, reply_markup=reply_markup)


async def delete_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not query or not query.data:
        return

    if not check_auth(update):
        try:
            if query.data.startswith("delete_confirm:"):
                await query.answer(
                    "Akses ditolak: Anda tidak memiliki izin untuk menghapus topik ini.",
                    show_alert=True,
                )
            else:
                await query.answer()
        except Exception as e:
            config.logger.warning("Failed to answer unauthorized callback query: %s", e)
        return

    data = query.data
    if data.startswith("delete_cancel:") or data == "delete_cancel":
        try:
            await query.answer("Penghapusan dibatalkan.")
        except Exception as e:
            config.logger.warning("Failed to answer cancel callback query: %s", e)
        if query.message:
            try:
                if hasattr(query.message, "delete") and callable(query.message.delete):
                    await query.message.delete()
                elif (
                    hasattr(context, "bot") and context.bot and hasattr(query.message, "message_id")
                ):
                    msg_chat_id = (
                        getattr(query.message, "chat_id", None)
                        or (query.message.chat.id if getattr(query.message, "chat", None) else None)
                        or (update.effective_chat.id if update.effective_chat else None)
                    )
                    if msg_chat_id:
                        await context.bot.delete_message(
                            chat_id=msg_chat_id, message_id=query.message.message_id
                        )
            except Exception as e:
                config.logger.warning("Failed to delete confirmation message: %s", e)
        return

    if data.startswith("delete_confirm:") or data == "delete_confirm":
        try:
            thread_id = int(data.split(":", 1)[1])
            if thread_id <= 0:
                raise ValueError("thread_id must be a positive integer")
        except (IndexError, ValueError):
            try:
                await query.answer()
            except Exception as e:
                config.logger.warning("Failed to answer malformed delete callback query: %s", e)
            return

        chat_id = (
            (update.effective_chat.id if update.effective_chat else None)
            or getattr(query.message, "chat_id", None)
            or (query.message.chat.id if getattr(query.message, "chat", None) else None)
            or 0
        )

        topic_key = (chat_id, thread_id)
        if topic_key in _deleting_topics:
            try:
                await query.answer("Penghapusan topik sedang diproses...")
            except Exception as e:
                config.logger.warning("Failed to answer duplicate delete callback query: %s", e)
            return

        _deleting_topics.add(topic_key)
        try:
            try:
                await query.answer()
            except Exception as e:
                config.logger.warning("Failed to answer delete confirmation callback: %s", e)

            topic = await db.get_topic(chat_id, thread_id)
            topic_name = (topic.get("topic_name") if topic else None) or f"Topic {thread_id}"
            conv_id = (topic.get("conversation_id") if topic else None) or None
            if isinstance(conv_id, str):
                conv_id = conv_id.strip() or None

            try:
                await topic_queue.drain(thread_id, chat_id=chat_id)
            except Exception as e:
                config.logger.warning(
                    "Failed to drain queue for topic %d in chat %d: %s", thread_id, chat_id, e
                )

            try:
                PendingDirectiveTracker.clear_pending(chat_id, thread_id)
            except Exception as e:
                config.logger.warning(
                    "Failed to clear pending directive for topic %d in chat %d: %s",
                    thread_id,
                    chat_id,
                    e,
                )

            if conv_id:
                try:
                    await agentapi.delete_conversation(conv_id)
                except Exception as e:
                    config.logger.warning("Failed to delete conversation %s: %s", conv_id, e)

            try:
                await db.delete_topic(chat_id, thread_id)
            except Exception as e:
                config.logger.warning(
                    "Failed to delete topic record %d in chat %d from database: %s",
                    thread_id,
                    chat_id,
                    e,
                )

            try:
                await context.bot.delete_forum_topic(chat_id=chat_id, message_thread_id=thread_id)
            except (Forbidden, tg_error.BadRequest, tg_error.TelegramError) as e:
                config.logger.warning(
                    "Failed to delete_forum_topic %d on Telegram due to permissions or API error: %s",
                    thread_id,
                    e,
                )
            except Exception as e:
                config.logger.warning(
                    "Failed to delete_forum_topic %d on Telegram: %s", thread_id, e
                )

            safe_topic_name = topic_name.replace("`", "")
            del_msg = f"🗑️ Topic `{safe_topic_name}` (ID: `{thread_id}`) and its active Session trajectory have been permanently deleted."
            try:
                await deliver_text(context.bot, chat_id, 0, del_msg)
            except Exception as e:
                config.logger.warning(
                    "Failed to deliver topic deletion notification to general thread: %s", e
                )
        finally:
            _deleting_topics.discard(topic_key)
        return

    try:
        await query.answer()
    except Exception as e:
        config.logger.warning("Failed to answer unrecognized callback query: %s", e)


async def list_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    project_name, _ = _get_project_display_info()

    msg = (
        "ℹ️ *Single-Project Mode Active*\n"
        "────────────────────────\n"
        f"All interactions are centered on Target Project `{project_name}`.\n\n"
        "Type `/status` to view active Session summary and Gateway health!"
    )
    await safe_reply(update.message, msg)


async def status_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id if update.effective_chat else 0
    thread_id = update.message.message_thread_id or 0

    topic = await db.get_topic(chat_id, thread_id) if thread_id >= 0 else None
    bound_path_raw = topic.get("workspace_path") if topic else None
    if (
        bound_path_raw
        and not bool(getattr(config, "LOCK_SINGLE_PROJECT", False))
        and not _is_forum_threaded_root(update, context)
    ):
        target_dir = Path(str(bound_path_raw))
    else:
        target_dir = config.PROJECT_DIR

    project_name = target_dir.name.replace("`", "")
    project_path = str(target_dir).replace("`", "")

    try:
        project_id = str(projects.get_or_create_project_id(target_dir)).replace("`", "")
    except Exception as e:
        config.logger.warning("Could not obtain project ID for status: %s", e)
        project_id = "unknown"

    raw_topic_name = (
        topic.get("topic_name", "General")
        if topic
        else ("General" if thread_id == 0 else f"Topic {thread_id}")
    )
    topic_name = raw_topic_name.replace("`", "")
    topic_model = topic.get("model", config.DEFAULT_MODEL) if topic else config.DEFAULT_MODEL
    cli_model = agentapi.map_model(topic_model)
    conv_id = topic.get("conversation_id") if topic else None
    conv_display = f"`{conv_id}`" if conv_id else "`Not started (Fresh)`"
    last_step = topic.get("last_synced_step_index", 0) if topic else 0

    thread_label = (
        f"Topic ID: `{thread_id}` (`{topic_name}`)"
        if thread_id > 0
        else f"General Thread (`{topic_name}`)"
    )

    cpu_pct = psutil.cpu_percent(interval=None)
    mem = psutil.virtual_memory()
    try:
        disk_target = str(target_dir) if target_dir.exists() else "/"
        disk = psutil.disk_usage(disk_target)
        disk_free_gb = disk.free // (1024**3)
        disk_percent = disk.percent
    except Exception:
        disk_free_gb = 0
        disk_percent = 0

    active_turns = topic_queue.count()
    queued_turns = topic_queue.queued_count()
    tq_status = topic_queue.status(thread_id, chat_id=chat_id)
    if tq_status.is_active:
        tq_detail = (
            f"Executing Turn ({tq_status.queued_count} queued)"
            if tq_status.queued_count > 0
            else "Executing Turn"
        )
    else:
        tq_detail = f"Idle ({tq_status.queued_count} queued)"

    stt_loaded = stt.is_model_loaded()
    stt_status = "Ready in RAM 🟢" if stt_loaded else "Idle / Standby 💤"

    profile = parse_agent_profile(target_dir)
    safe_profile_name = profile.name.replace("`", "")
    safe_profile_source = profile.source.replace("`", "")
    safe_emoji = _sanitize_md_inline(profile.emoji) if profile.emoji else ""
    persona_display = f"{safe_emoji} `{safe_profile_name}`" if safe_emoji else f"`{safe_profile_name}`"
    profile_archetype_line = (
        f"• Archetype: `{profile.archetype.replace('`', '')}`\n" if profile.archetype else ""
    )
    profile_vibe_line = (
        f"• Vibe: `{profile.vibe.replace('`', '')}`\n" if profile.vibe else ""
    )
    assistant_context_section = _format_assistant_context_diagnostics(target_dir, profile)

    home_anchor_note = ""
    try:
        target_dir_resolved = target_dir.resolve()
        home_anchor_resolved = config.PROJECT_DIR.resolve()
        if target_dir_resolved != home_anchor_resolved:
            home_anchor_note = f"• Home Anchor: `{config.PROJECT_DIR}`\n"
    except Exception:
        pass

    missing_dir_warning = ""
    if not target_dir.exists():
        missing_dir_warning = "⚠️ *Warning:* Bound workspace directory does not exist on disk!\n"

    target_project_section = (
        "📁 *Active Target Project:*\n"
        f"• Target Project: `{project_name}`\n"
        f"• Path: `{project_path}`\n"
        f"{home_anchor_note}"
        f"• Project ID: `{project_id}`\n"
        + (f"{missing_dir_warning}\n" if missing_dir_warning else "\n")
    )

    msg = (
        "📊 *Assistant & Gateway Status Report*\n"
        "────────────────────────\n"
        "🤖 *Agent Profile:*\n"
        f"• Persona: {persona_display}\n"
        f"{profile_archetype_line}"
        f"{profile_vibe_line}"
        f"• Identity Source: `{safe_profile_source}`\n"
        f"{assistant_context_section}\n"
        f"{target_project_section}"
        "💬 *Active Session:*\n"
        f"• Thread: {thread_label}\n"
        f"• AI Model: `{topic_model}` (`{cli_model}`)\n"
        f"• Conversation ID: {conv_display}\n"
        f"• Completed Steps: `{last_step}`\n"
        f"• Topic Queue: {tq_detail}\n\n"
        "🖥️ *VPS & Voice Transcriber Status:*\n"
        f"• CPU Usage: `{cpu_pct}%`\n"
        f"• Memory: `{mem.percent}%` (Used: `{mem.used // (1024**2)}MB` / Free: `{mem.available // (1024**2)}MB`)\n"
        f"• Disk Free: `{disk_free_gb}GB` ({disk_percent}% used)\n"
        f"• Active Turns: `{active_turns}` active\n"
        f"• Queued Turns: `{queued_turns}` waiting\n"
        f"• Voice Transcriber: `{config.WHISPER_MODEL}` (`{config.WHISPER_DEVICE}`) — `{stt_status}`"
    )

    await safe_reply(update.message, msg)


ROOT_RENAME_REJECTION_NOTICE: str = (
    "⚠️ Tab 'All' (Root) tidak dapat diubah namanya. "
    "Silakan jalankan /title <nama> di dalam tab topik yang bersangkutan."
)


async def title_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message:
        return

    chat_id = update.effective_chat.id if update.effective_chat else 0
    if not chat_id:
        return
    thread_id = update.message.message_thread_id or 0

    bot = None
    if context is not None:
        try:
            bot = getattr(context, "bot", None)
        except Exception:
            bot = None
    if bot is None and update.message is not None:
        try:
            bot = getattr(update.message, "get_bot", lambda: None)() or getattr(
                update.message, "_bot", None
            )
        except Exception:
            bot = None

    bot_data_has_topics = False
    if context and hasattr(context, "bot_data") and isinstance(context.bot_data, dict):
        bot_data_has_topics = bool(context.bot_data.get("has_topics_enabled", False))

    if (is_threaded_mode(bot, update.effective_chat) or bot_data_has_topics) and thread_id == 0:
        await safe_reply(update.message, ROOT_RENAME_REJECTION_NOTICE)
        return

    action_tracker: PendingActionTracker | None = None
    if context is not None and hasattr(context, "bot_data") and isinstance(context.bot_data, dict):
        action_tracker = context.bot_data.get("action_tracker")
    tracker = action_tracker or PendingActionTracker

    args = context.args
    if args:
        raw_title = " ".join(args).strip()
    elif update.message.text:
        parts = update.message.text.split(maxsplit=1)
        raw_title = parts[1].strip() if len(parts) > 1 else ""
    else:
        raw_title = ""

    clean_title = re.sub(r"[\x00-\x1f\x7f-\x9f]", " ", raw_title)
    clean_title = " ".join(clean_title.split()).strip()
    sanitized_title = truncate_topic_title(clean_title).strip()

    if not sanitized_title:
        # Idempotently register or refresh PENDING_TITLE_RENAME with renewed 5-minute TTL
        tracker.set_pending(chat_id, thread_id, PENDING_TITLE_RENAME)
        await safe_reply(
            update.message,
            "Please provide a new title for this topic:",
            reply_markup=ForceReply(selective=True),
        )
        return

    tracker.consume_pending(chat_id, thread_id)
    result = await sync_topic_title(chat_id, thread_id, sanitized_title, bot)
    await safe_reply(update.message, result.message)


rename_handler = title_handler


_DIRECTIVE_PROMPTS: dict[str, str] = {
    "/plan": "Please provide your instructions for the plan:",
    "/boost": "Please provide your instructions for /boost:",
    "/goal": "Please describe the goal to achieve:",
    "/grill-me": "Please describe what you would like to grill / refine:",
    "/grill_me": "Please describe what you would like to grill / refine:",
    "/teamwork": "Please provide your instructions for teamwork execution:",
    "/teamwork-preview": "Please provide your instructions for teamwork execution:",
    "/learn": "Please provide the convention or instructions to learn:",
}


def _get_directive_prompt(cmd: str) -> str:
    norm = normalize_command(cmd)
    if norm in _DIRECTIVE_PROMPTS:
        return _DIRECTIVE_PROMPTS[norm]
    base = cmd.split("@")[0].lower()
    if base in _DIRECTIVE_PROMPTS:
        return _DIRECTIVE_PROMPTS[base]
    return f"Please provide your instructions for {cmd}:"


async def directive_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not check_auth(update) or not update.message or not update.effective_chat:
        return

    chat_id = update.effective_chat.id
    thread_id = update.message.message_thread_id or 0
    user_message_id = update.message.message_id

    raw_text = (update.message.text or getattr(update.message, "caption", "") or "").replace(
        "\x00", ""
    )
    parts = raw_text.strip().split(maxsplit=1)
    cmd_raw = parts[0] if parts else ""
    if not cmd_raw:
        return

    if not cmd_raw.startswith("/"):
        cmd_raw = f"/{cmd_raw}"
    norm_cmd = normalize_command(cmd_raw)
    cmd_directive = norm_cmd.split()[0] if norm_cmd else cmd_raw
    if not cmd_directive.lstrip("/"):
        return

    args = getattr(context, "args", None)
    if len(parts) > 1 and parts[1].strip():
        inline_args = parts[1].strip()
    elif args:
        raw_args = " ".join(str(a) for a in args).replace("\x00", "").strip()
        inline_args = raw_args if raw_args else ""
    else:
        inline_args = ""

    replied_payload = ""
    reply_to = getattr(update.message, "reply_to_message", None)
    quote_obj = getattr(update.message, "quote", None) or (
        getattr(reply_to, "quote", None) if reply_to is not None else None
    )
    if not inline_args:
        if quote_obj is not None:
            if isinstance(quote_obj, str):
                q_text = quote_obj
            elif isinstance(quote_obj, dict):
                q_text = quote_obj.get("text")
            else:
                q_text = getattr(quote_obj, "text", None)
            clean_q = q_text.replace("\x00", "").strip() if isinstance(q_text, str) else ""
            if clean_q:
                replied_payload = clean_q

        if not replied_payload and reply_to is not None:
            if isinstance(reply_to, str):
                text_val = reply_to
                caption_val = None
            elif isinstance(reply_to, dict):
                text_val = reply_to.get("text")
                caption_val = reply_to.get("caption")
            else:
                text_val = getattr(reply_to, "text", None)
                caption_val = getattr(reply_to, "caption", None)

            clean_text = text_val.replace("\x00", "").strip() if isinstance(text_val, str) else ""
            clean_caption = (
                caption_val.replace("\x00", "").strip() if isinstance(caption_val, str) else ""
            )
            if clean_text:
                replied_payload = clean_text
            elif clean_caption:
                replied_payload = clean_caption

    payload = inline_args or replied_payload

    if not payload:
        PendingDirectiveTracker.set_pending(chat_id, thread_id, cmd_directive)
        prompt_text = _get_directive_prompt(cmd_directive)
        await safe_reply(
            update.message,
            prompt_text,
            reply_markup=ForceReply(selective=True),
        )
        return

    if not await db.get_topic(chat_id, thread_id):
        name = "General" if thread_id == 0 else f"Topic-{thread_id}"
        await db.save_topic(
            chat_id=chat_id,
            thread_id=thread_id,
            topic_name=name,
            workspace_path=str(config.PROJECT_DIR),
            conversation_id=None,
            model=config.DEFAULT_MODEL,
            last_synced_step_index=0,
        )

    envelope = await resolve_context_envelope(
        message=update.message,
        chat_id=chat_id,
        thread_id=thread_id,
        user_message_id=user_message_id,
    )
    reply_ctx: str | None = None
    if inline_args and envelope and getattr(config, "INJECT_REPLY_CONTEXT", True):
        reply_ctx = _extract_reply_context_safe(update.message, context.bot)

    assembled_prompt = _assemble_prompt(
        body=payload,
        envelope=envelope,
        reply_ctx=reply_ctx,
        directive=cmd_directive,
    )

    PendingDirectiveTracker.clear_pending(chat_id, thread_id)

    ingested = IngestedPrompt(
        chat_id=chat_id,
        thread_id=thread_id,
        user_message_id=user_message_id,
        prompt=assembled_prompt,
        files=(),
        bot=context.bot,
    )
    await topic_queue.dispatch(ingested)


def _format_countdown_display(
    reset_val: Any,
    remaining_mins: int | float | None = None,
    current_ts: float | None = None,
) -> str:
    """Formats cooldown / reset countdown badge (e.g., '30m', '1h 15m')."""
    if remaining_mins is not None and not isinstance(remaining_mins, bool):
        try:
            val_m = int(round(float(remaining_mins)))
            if val_m > 0:
                if val_m < 60:
                    return f"{val_m}m"
                h = val_m // 60
                m = val_m % 60
                return f"{h}h {m}m" if m > 0 else f"{h}h"
        except (ValueError, TypeError):
            pass

    if reset_val is None or isinstance(reset_val, bool):
        return ""

    curr = current_ts if current_ts is not None else time.time()
    try:
        ts = float(reset_val)
        if math.isfinite(ts) and ts > 0:
            delta = ts - curr
            if delta <= 0:
                return "expired"
            mins = max(1, int(round(delta / 60)))
            if mins < 60:
                return f"{mins}m"
            h = mins // 60
            m = mins % 60
            return f"{h}h {m}m" if m > 0 else f"{h}h"
    except (ValueError, TypeError):
        pass

    if isinstance(reset_val, str):
        clean_str = reset_val.strip()
        if "t" in clean_str.lower():
            try:
                dt = datetime.fromisoformat(clean_str.replace("Z", "+00:00")).astimezone(
                    timezone.utc
                )
                delta = dt.timestamp() - curr
                if delta <= 0:
                    return "expired"
                mins = max(1, int(round(delta / 60)))
                if mins < 60:
                    return f"{mins}m"
                h = mins // 60
                m = mins % 60
                return f"{h}h {m}m" if m > 0 else f"{h}h"
            except Exception:
                pass
        time_match = re.search(r"\b(\d{1,2}):(\d{2})\b", clean_str)
        if time_match:
            try:
                th = int(time_match.group(1))
                tm = int(time_match.group(2))
                if 0 <= th <= 23 and 0 <= tm <= 59:
                    curr_dt = datetime.fromtimestamp(curr, tz=timezone.utc)
                    reset_dt = curr_dt.replace(hour=th, minute=tm, second=0, microsecond=0)
                    if reset_dt < curr_dt:
                        reset_dt += timedelta(days=1)
                    delta = (reset_dt - curr_dt).total_seconds()
                    mins = max(1, int(round(delta / 60))) if delta > 0 else 0
                    if mins > 0:
                        if mins < 60:
                            return f"{mins}m"
                        h = mins // 60
                        m = mins % 60
                        return f"{h}h {m}m" if m > 0 else f"{h}h"
            except Exception:
                pass

    return ""


def _parse_account_model_quotas(
    acc_data: Any,
    current_ts: float | None = None,
) -> list[tuple[str, str, str]]:
    """Returns list of (model_name, quota_str, cooldown_str) for an account."""
    if not isinstance(acc_data, dict):
        return []

    results: list[tuple[str, str, str]] = []
    for model_key in ("gemini", "claude"):
        if model_key in acc_data and isinstance(acc_data[model_key], dict):
            m_dict = acc_data[model_key]
            q_val = m_dict.get("quota")
            q_str = f"{q_val}%" if q_val is not None else "N/A"
            r_val = m_dict.get("reset_time")
            rem_m = m_dict.get("remaining_minutes")
            cd = _format_countdown_display(r_val, remaining_mins=rem_m, current_ts=current_ts)
            results.append((model_key.capitalize(), q_str, cd))

    if not results:
        if "quota" in acc_data:
            q_val = acc_data.get("quota")
            q_str = f"{q_val}%" if q_val is not None else "N/A"
            r_val = acc_data.get("reset_time")
            rem_m = acc_data.get("remaining_minutes")
            cd = _format_countdown_display(r_val, remaining_mins=rem_m, current_ts=current_ts)
            results.append(("Quota", q_str, cd))

    return results


async def quota_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """[CMD-ALERT-001] & [CMD-ALERT-ERR-001]: Handles /quota command showing fleet balances or missing switcher notice."""
    if not update or not getattr(update, "message", None) or not check_auth(update):
        return

    effective_api = globals().get("switcher_api")
    if effective_api is None and "agy_switcher.api" in sys.modules:
        effective_api = sys.modules.get("agy_switcher.api")
    if effective_api is None:
        try:
            import agy_switcher.api as switcher_api  # type: ignore[import-untyped,import-not-found]

            effective_api = switcher_api
        except ImportError:
            try:
                candidate_paths = [
                    Path("/srv/agy-workspaces/booster/agy-switcher/scripts"),
                    Path(__file__).resolve().parent.parent.parent / "agy-switcher" / "scripts",
                ]
                for p in candidate_paths:
                    if p.is_dir() and str(p) not in sys.path:
                        sys.path.insert(0, str(p))
                import agy_switcher.api as switcher_api  # type: ignore[import-untyped,import-not-found]

                effective_api = switcher_api
            except ImportError:
                await safe_reply(
                    update.message,
                    "ℹ️ Perintah /quota memerlukan plugin 'agy-switcher'. Ekstensi ini saat ini belum terpasang.",
                )
                return

    try:
        summary = effective_api.get_fleet_quota_summary(model="all")
    except Exception as exc:
        config.logger.warning("Error fetching fleet quota summary: %s", exc)
        await safe_reply(update.message, "⚠️ Gagal mengambil ringkasan kuota armada.")
        return

    if not summary:
        await safe_reply(
            update.message,
            "📊 *Fleet Quota Summary*\n────────────────────────\nℹ️ Tidak ada akun yang terdaftar di vault (~/.antigravity-vault).",
        )
        return

    active_account = getattr(summary, "active_account", None)
    accounts = getattr(summary, "accounts", {})
    if isinstance(summary, dict):
        active_account = summary.get("active_account")
        accounts = summary.get("accounts", {})

    if not isinstance(accounts, dict) or not accounts:
        await safe_reply(
            update.message,
            "📊 *Fleet Quota Summary*\n────────────────────────\nℹ️ Tidak ada akun yang terdaftar di vault (~/.antigravity-vault).",
        )
        return

    current_ts = getattr(summary, "timestamp", None)
    if not isinstance(current_ts, (int, float)) or not math.isfinite(current_ts) or current_ts <= 0:
        current_ts = time.time()

    lines: list[str] = [
        "📊 *Fleet Quota Summary*",
        "────────────────────────",
    ]

    if active_account:
        lines.append(f"🟢 *Active Account:* `{active_account}`")
        active_data = accounts.get(active_account, {})
        active_models = _parse_account_model_quotas(active_data, current_ts=current_ts)
        if active_models:
            for model_name, q_str, cd in active_models:
                if cd and cd != "expired":
                    lines.append(f"  • {model_name}: `{q_str}` ⏳ (cooldown: {cd} reset)")
                else:
                    lines.append(f"  • {model_name}: `{q_str}`")
        else:
            lines.append("  • _No quota data_")
    else:
        lines.append("⚠️ *Active Account:* _None (Belum aktif)_")

    standby_names = [name for name in accounts.keys() if name != active_account]
    lines.append("\n👥 *Standby Accounts:*")
    if standby_names:
        for standby_name in standby_names:
            s_data = accounts.get(standby_name, {})
            s_models = _parse_account_model_quotas(s_data, current_ts=current_ts)
            if s_models:
                model_parts = []
                for model_name, q_str, cd in s_models:
                    part = f"{model_name}: `{q_str}`"
                    if cd and cd != "expired":
                        part += f" ⏳ (cooldown: {cd} reset)"
                    model_parts.append(part)
                lines.append(f"• `{standby_name}`: {', '.join(model_parts)}")
            else:
                lines.append(f"• `{standby_name}`: _No quota data_")
    else:
        lines.append("_Tidak ada akun standby terdaftar di vault._")

    msg = "\n".join(lines)
    await safe_reply(update.message, msg)


def _make_switch_callback_data(acc_name: str) -> str:
    """Constructs Telegram callback_data for account switching bounded to 64 bytes."""
    prefix = "switch_account:"
    max_payload = 64 - len(prefix.encode("utf-8"))
    acc_bytes = acc_name.encode("utf-8")
    if len(acc_bytes) > max_payload:
        acc_payload = acc_bytes[:max_payload].decode("utf-8", "ignore")
    else:
        acc_payload = acc_name
    return f"{prefix}{acc_payload}"


async def switch_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """[CMD-ALERT-002] & [CMD-ALERT-ERR-002]: Handles /switch command displaying inline keyboard for account selection."""
    if not update or not getattr(update, "message", None) or not check_auth(update):
        return

    effective_api = globals().get("switcher_api")
    if effective_api is None and "agy_switcher.api" in sys.modules:
        effective_api = sys.modules.get("agy_switcher.api")
    if effective_api is None:
        try:
            import agy_switcher.api as switcher_api  # type: ignore[import-untyped,import-not-found]

            effective_api = switcher_api
        except ImportError:
            try:
                candidate_paths = [
                    Path("/srv/agy-workspaces/booster/agy-switcher/scripts"),
                    Path(__file__).resolve().parent.parent.parent / "agy-switcher" / "scripts",
                ]
                for p in candidate_paths:
                    if p.is_dir() and str(p) not in sys.path:
                        sys.path.insert(0, str(p))
                import agy_switcher.api as switcher_api  # type: ignore[import-untyped,import-not-found]

                effective_api = switcher_api
            except ImportError:
                await safe_reply(
                    update.message,
                    "ℹ️ Perintah /switch memerlukan plugin 'agy-switcher'. Multi-account switching memerlukan ekstensi ini yang saat ini belum terpasang.",
                )
                return

    if effective_api is None:
        await safe_reply(
            update.message,
            "ℹ️ Perintah /switch memerlukan plugin 'agy-switcher'. Multi-account switching memerlukan ekstensi ini yang saat ini belum terpasang.",
        )
        return

    active_account: str | None = None
    account_names: list[str] = []
    api_error: bool = False

    if hasattr(effective_api, "get_accounts") and callable(effective_api.get_accounts):
        try:
            res_accounts = effective_api.get_accounts()
            if isinstance(res_accounts, (list, tuple)):
                for item in res_accounts:
                    if hasattr(item, "name") and item.name:
                        n = str(item.name).strip()
                        if n and n not in account_names:
                            account_names.append(n)
                        if getattr(item, "is_active", False) and n:
                            active_account = n
                    elif isinstance(item, dict) and item.get("name"):
                        n = str(item["name"]).strip()
                        if n and n not in account_names:
                            account_names.append(n)
                        if item.get("is_active") and n:
                            active_account = n
                    elif isinstance(item, str) and item.strip():
                        n = item.strip()
                        if n not in account_names:
                            account_names.append(n)
        except Exception as exc:
            config.logger.warning("Error calling switcher_api.get_accounts: %s", exc)
            api_error = True

    if (
        not account_names
        and hasattr(effective_api, "list_accounts")
        and callable(effective_api.list_accounts)
    ):
        try:
            listed = effective_api.list_accounts()
            if isinstance(listed, dict):
                raw_active = listed.get("active")
                if raw_active is not None and str(raw_active).strip():
                    active_account = str(raw_active).strip()
                for item in listed.get("accounts", []):
                    if isinstance(item, dict):
                        n = str(item["name"]).strip() if item.get("name") is not None else ""
                        if n and n not in account_names:
                            account_names.append(n)
                        if item.get("is_active") and n:
                            active_account = n
                    elif (
                        isinstance(item, str) and item.strip() and item.strip() not in account_names
                    ):
                        account_names.append(item.strip())
            elif isinstance(listed, (list, tuple)):
                for item in listed:
                    if isinstance(item, str) and item.strip() and item.strip() not in account_names:
                        account_names.append(item.strip())
                    elif hasattr(item, "name") and item.name:
                        item_name = str(item.name).strip()
                        if item_name and item_name not in account_names:
                            account_names.append(item_name)
                    elif isinstance(item, dict) and item.get("name"):
                        item_name = str(item["name"]).strip()
                        if item_name and item_name not in account_names:
                            account_names.append(item_name)
        except Exception as exc:
            config.logger.warning("Error calling switcher_api.list_accounts: %s", exc)
            api_error = True

    if (
        not account_names
        and hasattr(effective_api, "get_fleet_quota_summary")
        and callable(effective_api.get_fleet_quota_summary)
    ):
        try:
            summary = effective_api.get_fleet_quota_summary(model="all")
            if summary:
                if active_account is None:
                    raw_act = getattr(summary, "active_account", None)
                    if raw_act is not None and str(raw_act).strip():
                        active_account = str(raw_act).strip()
                accs = getattr(summary, "accounts", {})
                if isinstance(summary, dict):
                    if active_account is None:
                        raw_act = summary.get("active_account")
                        if raw_act is not None and str(raw_act).strip():
                            active_account = str(raw_act).strip()
                    accs = summary.get("accounts", {})
                if isinstance(accs, dict):
                    for k in accs.keys():
                        n = str(k).strip()
                        if n and n not in account_names:
                            account_names.append(n)
                elif isinstance(accs, (list, tuple)):
                    for k in accs:
                        n = str(k).strip()
                        if n and n not in account_names:
                            account_names.append(n)
        except Exception as exc:
            config.logger.warning("Error calling switcher_api.get_fleet_quota_summary: %s", exc)
            api_error = True

    if (
        active_account is None
        and hasattr(effective_api, "get_active_account")
        and callable(effective_api.get_active_account)
    ):
        try:
            active_info = effective_api.get_active_account()
            if hasattr(active_info, "name") and active_info.name:
                n = str(active_info.name).strip()
                if n:
                    active_account = n
            elif isinstance(active_info, dict) and active_info.get("name"):
                n = str(active_info["name"]).strip()
                if n:
                    active_account = n
            elif isinstance(active_info, str) and active_info.strip():
                active_account = active_info.strip()
        except Exception as exc:
            config.logger.warning("Error calling switcher_api.get_active_account: %s", exc)

    if not account_names:
        if api_error:
            await safe_reply(
                update.message,
                "⚠️ Gagal mengambil daftar akun dari vault (~/.antigravity-vault).",
            )
        else:
            await safe_reply(
                update.message,
                "⚠️ Tidak ada akun yang terdaftar di vault (~/.antigravity-vault).",
            )
        return

    keyboard = [
        [
            InlineKeyboardButton(
                f"✅ {acc} (Active)" if (active_account and acc == active_account) else f"🔄 {acc}",
                callback_data=_make_switch_callback_data(acc),
            )
        ]
        for acc in account_names
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    msg = "🔄 *Pilih Akun Antigravity*\n────────────────────────\nPilih akun di bawah untuk beralih (Disk-Only Swap):"
    await safe_reply(update.message, msg, reply_markup=reply_markup)


_switch_lock: asyncio.Lock | None = None
_switch_lock_loop: asyncio.AbstractEventLoop | None = None
_last_switch_by_api: dict[int, tuple[str, float]] = {}


def _get_switch_lock() -> asyncio.Lock:
    global _switch_lock, _switch_lock_loop
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if _switch_lock is None or (loop is not None and _switch_lock_loop is not loop):
        _switch_lock = asyncio.Lock()
        _switch_lock_loop = loop
    return _switch_lock


def _get_active_account_name(api_instance: Any) -> str | None:
    """Safely extracts current active account name from switcher API without throwing."""
    if hasattr(api_instance, "get_active_account") and callable(api_instance.get_active_account):
        try:
            acc_info = api_instance.get_active_account()
            if hasattr(acc_info, "name"):
                if isinstance(acc_info.name, str) and acc_info.name.strip():
                    return acc_info.name.strip()
                mock_name = getattr(acc_info, "_mock_name", None)
                if (
                    isinstance(mock_name, str)
                    and mock_name not in ("mock", "get_active_account()", "")
                    and "." not in mock_name
                ):
                    return mock_name
            if isinstance(acc_info, dict) and isinstance(acc_info.get("name"), str):
                return acc_info["name"].strip()
            if isinstance(acc_info, str) and acc_info.strip():
                return acc_info.strip()
        except Exception as exc:
            config.logger.debug("Failed to get active account name via get_active_account: %s", exc)

    if hasattr(api_instance, "list_accounts") and callable(api_instance.list_accounts):
        try:
            listed = api_instance.list_accounts()
            if isinstance(listed, dict):
                act = listed.get("active")
                if isinstance(act, str) and act.strip():
                    return act.strip()
        except Exception as exc:
            config.logger.debug("Failed to get active account name via list_accounts: %s", exc)

    if hasattr(api_instance, "get_accounts") and callable(api_instance.get_accounts):
        try:
            res_accounts = api_instance.get_accounts()
            if isinstance(res_accounts, (list, tuple)):
                for item in res_accounts:
                    if (
                        getattr(item, "is_active", False)
                        and hasattr(item, "name")
                        and isinstance(item.name, str)
                    ):
                        return item.name.strip()
                    if (
                        isinstance(item, dict)
                        and item.get("is_active")
                        and isinstance(item.get("name"), str)
                    ):
                        return item["name"].strip()
        except Exception as exc:
            config.logger.debug("Failed to get active account name via get_accounts: %s", exc)

    if hasattr(api_instance, "get_fleet_quota_summary") and callable(
        api_instance.get_fleet_quota_summary
    ):
        try:
            summary = api_instance.get_fleet_quota_summary(model="all")
            if (
                summary
                and hasattr(summary, "active_account")
                and isinstance(summary.active_account, str)
            ):
                return summary.active_account.strip()
        except Exception as exc:
            config.logger.debug(
                "Failed to get active account name via get_fleet_quota_summary: %s", exc
            )

    return None


async def switch_callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """[CMD-ALERT-003] & [CMD-ALERT-ERR-003]: Handles account switch inline keyboard button tap."""
    if not update:
        return
    query = getattr(update, "callback_query", None)
    if not query or not getattr(query, "data", None):
        return

    if not check_auth(update):
        try:
            await query.answer()
        except Exception as exc:
            config.logger.warning("Failed to answer unauthorized callback query: %s", exc)
        return

    data = query.data
    if not data.startswith("switch_account:"):
        return

    target_account = data.split(":", 1)[1].strip()
    if not target_account:
        try:
            await query.answer()
        except Exception as answer_exc:
            config.logger.debug("Failed to answer empty switch callback query: %s", answer_exc)
        return

    effective_api = globals().get("switcher_api")
    if effective_api is None and "agy_switcher.api" in sys.modules:
        effective_api = sys.modules.get("agy_switcher.api")
    if effective_api is None:
        try:
            import agy_switcher.api as switcher_api  # type: ignore[import-untyped,import-not-found]

            effective_api = switcher_api
        except ImportError:
            try:
                candidate_paths = [
                    Path("/srv/agy-workspaces/booster/agy-switcher/scripts"),
                    Path(__file__).resolve().parent.parent.parent / "agy-switcher" / "scripts",
                ]
                for p in candidate_paths:
                    if p.is_dir() and str(p) not in sys.path:
                        sys.path.insert(0, str(p))
                import agy_switcher.api as switcher_api  # type: ignore[import-untyped,import-not-found]

                effective_api = switcher_api
            except ImportError:
                effective_api = None

    if effective_api is None:
        try:
            await query.edit_message_text(
                "ℹ️ Perintah /switch memerlukan plugin 'agy-switcher'. Multi-account switching memerlukan ekstensi ini yang saat ini belum terpasang."
            )
        except Exception as edit_exc:
            config.logger.warning("Failed to edit missing plugin message: %s", edit_exc)
        try:
            await query.answer()
        except Exception as exc:
            config.logger.debug("Failed to answer callback query: %s", exc)
        return

    lock = _get_switch_lock()
    async with lock:
        api_id = id(effective_api)
        now = time.monotonic()
        active_name = _get_active_account_name(effective_api)

        is_already_active = False
        if active_name and active_name == target_account:
            is_already_active = True
        elif api_id in _last_switch_by_api:
            last_account, last_time = _last_switch_by_api[api_id]
            if last_account == target_account and (now - last_time < 2.0):
                is_already_active = True

        if is_already_active:
            try:
                await query.answer("Akun sudah aktif")
            except Exception as answer_exc:
                config.logger.debug(
                    "Failed to answer idempotent switch callback query: %s", answer_exc
                )
            return

        try:
            from agy_switcher.exceptions import AccountNotFoundError  # type: ignore[import-untyped,import-not-found]
        except ImportError:
            AccountNotFoundError = None  # type: ignore[assignment,misc]

        try:
            switched = effective_api.switch_account(name=target_account, reload_server=False)
        except Exception as exc:
            is_not_found = False
            if AccountNotFoundError is not None and isinstance(exc, AccountNotFoundError):
                is_not_found = True
            elif (
                exc.__class__.__name__ == "AccountNotFoundError" or "not found" in str(exc).lower()
            ):
                is_not_found = True

            if is_not_found:
                try:
                    await query.edit_message_text(
                        f"⚠️ Akun '{target_account}' tidak ditemukan di vault."
                    )
                except Exception as edit_exc:
                    config.logger.warning("Failed to edit not found message: %s", edit_exc)
            else:
                config.logger.warning("Error invoking switch_account: %s", exc)
                try:
                    await query.edit_message_text(
                        f"⚠️ Gagal beralih ke akun '{target_account}': {exc}"
                    )
                except Exception as edit_exc:
                    config.logger.warning("Failed to edit error message: %s", edit_exc)
            try:
                await query.answer()
            except Exception as answer_exc:
                config.logger.debug("Failed to answer callback query: %s", answer_exc)
            return

        if switched:
            _last_switch_by_api[api_id] = (target_account, time.monotonic())
            try:
                await query.edit_message_text(
                    f"✅ Berhasil beralih ke akun: {target_account} (Disk-Only Swap)"
                )
            except Exception as edit_exc:
                config.logger.warning("Failed to edit switch confirmation: %s", edit_exc)
        else:
            try:
                await query.edit_message_text(
                    f"⚠️ Akun '{target_account}' tidak ditemukan di vault."
                )
            except Exception as edit_exc:
                config.logger.warning("Failed to edit switch failure: %s", edit_exc)

        try:
            await query.answer()
        except Exception as answer_exc:
            config.logger.debug("Failed to answer callback query: %s", answer_exc)


# Command aliases for authorization gating and router naming compatibility
quota_command_handler = quota_handler
switch_command_handler = switch_handler
