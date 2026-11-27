import asyncio
import contextlib
import datetime
import errno
import inspect
import json
import logging
import math
import mimetypes
import os
import re
import signal
import sqlite3
import sys
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Protocol, runtime_checkable, Callable, Awaitable, Sequence, overload
from urllib.parse import unquote, urlparse

import fcntl
import threading

from . import config, db, agentapi
from .formatting import clean_agent_response, extract_transient_status

logger = logging.getLogger("agy_telemote.turn_runner")

_MEMORY_DB_LOCKS: dict[str, threading.Lock] = {}
_MEMORY_DB_LOCKS_MUTEX = threading.Lock()
_LAST_PANIC_DISPATCH: dict[str, float] = {}
_LAST_PANIC_DISPATCH_MUTEX = threading.Lock()


def _get_memory_db_lock(db_path: Path | str) -> threading.Lock:
    """Returns a process-wide thread lock mapped to the target database path."""
    try:
        resolved_key = str(Path(db_path).resolve())
    except Exception:
        resolved_key = str(db_path)
    with _MEMORY_DB_LOCKS_MUTEX:
        if resolved_key not in _MEMORY_DB_LOCKS:
            _MEMORY_DB_LOCKS[resolved_key] = threading.Lock()
        return _MEMORY_DB_LOCKS[resolved_key]


@runtime_checkable
class ProgressSink(Protocol):
    async def on_heartbeat(self) -> None: ...
    async def on_status(self, text: str) -> None: ...
    async def on_artifact(self, path: Path, mime_type: str) -> bool | None: ...
    async def on_milestone(self, text: str) -> bool | None: ...
    async def on_complete(self, text: str, artifacts: list[str]) -> None: ...
    async def on_error(self, error: str) -> None: ...

class InMemoryProgressSink:
    def __init__(self) -> None:
        self.heartbeats: int = 0
        self.statuses: list[str] = []
        self.artifacts: list[tuple[Path, str]] = []
        self.milestones: list[str] = []
        self.completed_text: Optional[str] = None
        self.completed_artifacts: list[str] = []
        self.errors: list[str] = []

    async def on_heartbeat(self) -> None:
        self.heartbeats += 1

    async def on_status(self, text: str) -> None:
        self.statuses.append(text)

    async def on_artifact(self, path: Path, mime_type: str) -> None:
        self.artifacts.append((path, mime_type))

    async def on_milestone(self, text: str) -> None:
        self.milestones.append(text)

    async def on_complete(self, text: str, artifacts: list[str]) -> None:
        self.completed_text = text
        self.completed_artifacts = list(artifacts)

    async def on_error(self, error: str) -> None:
        self.errors.append(error)

@dataclass
class TurnSession:
    chat_id: int
    thread_id: int
    conversation_id: Optional[str] = None
    workspace_path: Optional[str | Path] = None
    model: Optional[str] = None
    topic_name: Optional[str] = None
    last_synced_step_index: int = 0
    artifacts: Optional[list[str]] = None
    effort: Optional[str] = None
    delivered_milestones: Optional[list[str]] = None

    @classmethod
    def from_dict(cls, data: dict[str, Any], chat_id: int, thread_id: int) -> 'TurnSession':
        return cls(
            chat_id=chat_id,
            thread_id=thread_id,
            conversation_id=data.get("conversation_id"),
            workspace_path=data.get("workspace_path"),
            model=data.get("model"),
            topic_name=data.get("topic_name"),
            last_synced_step_index=data.get("last_synced_step_index", 0),
            artifacts=data.get("artifacts"),
            effort=data.get("effort"),
            delivered_milestones=data.get("delivered_milestones"),
        )

@dataclass(frozen=True)
class TurnResult:
    conversation_id: Optional[str]
    final_text: str
    artifacts: list[str]
    last_synced_step_index: int
    is_error: bool
    is_quota_exhausted: bool = False
    delivered_milestones: tuple[str, ...] = ()
    is_fleet_exhausted: bool = False
    rotation_result: Optional[Any] = None

def _preexec_setup():
    try:
        import ctypes
        libc = ctypes.CDLL("libc.so.6")
        PR_SET_PDEATHSIG = 1
        libc.prctl(PR_SET_PDEATHSIG, signal.SIGTERM)
    except Exception:
        pass
    try:
        os.setpgrp()
    except Exception:
        pass

ARTIFACT_TOOLS = frozenset({"write_to_file", "write_file", "edit_file"})
DELIVERABLE_EXTENSIONS = frozenset({
    ".md",
    ".pdf",
    ".png",
    ".jpg",
    ".jpeg",
    ".svg",
    ".html",
    ".csv",
    ".json",
})
SOURCE_CODE_EXTENSIONS = frozenset({
    ".py",
    ".ts",
    ".js",
    ".json",
    ".tsx",
    ".jsx",
})


def extract_artifact_candidate_path(parameters: dict[str, Any]) -> str | None:
    for key in ("Path", "TargetFile", "path", "file_path"):
        val = parameters.get(key)
        if val and isinstance(val, (str, Path)):
            s = str(val).strip()
            if s:
                return s
    return None


def is_deliverable_artifact(
    file_path: str | Path,
    parameters: dict[str, Any] | None = None,
    working_dir: str | Path | None = None,
) -> bool:
    params = parameters or {}
    if params.get("ArtifactMetadata"):
        return True

    p = Path(file_path)
    ext = p.suffix.lower()
    parts = p.parts
    is_artifact_dir = ".scratch" in parts or (".gemini" in parts and "brain" in parts)
    if not is_artifact_dir:
        try:
            p_resolved = p.resolve()
        except (OSError, ValueError, RuntimeError):
            p_resolved = None
        if p_resolved is not None and _is_in_safe_exchange_dir(p_resolved, working_dir=working_dir):
            is_artifact_dir = True

    if ext in SOURCE_CODE_EXTENSIONS:
        if not is_artifact_dir:
            return False
        if ext in {".py", ".ts", ".js", ".tsx", ".jsx"}:
            return False

    if ext in DELIVERABLE_EXTENSIONS:
        return True

    return False


def _is_in_safe_exchange_dir(
    resolved_file: Path,
    working_dir: str | Path | None = None,
) -> bool:
    """Return True if resolved_file resides inside a validated Exchange Directory."""
    exchange_root: Optional[Path] = None
    if working_dir is not None:
        try:
            exchange_root = _resolve_safe_exchange_root(Path(working_dir).resolve())
        except (OSError, ValueError, RuntimeError):
            return False
    else:
        explicit_exchange = getattr(config, "EXCHANGE_DIR", None)
        if explicit_exchange is not None:
            if not isinstance(explicit_exchange, (str, Path)):
                return False
            exchange_root = _validate_exchange_candidate(
                Path(explicit_exchange),
                resolved_file.parent,
                require_existing_dir=False,
            )
        else:
            explicit_hub = getattr(config, "ASSISTANT_HUB_ROOT", None)
            hub_root_resolved: Optional[Path] = None
            if isinstance(explicit_hub, (str, Path)):
                try:
                    hub_root_resolved = Path(explicit_hub).resolve()
                except (OSError, ValueError, RuntimeError):
                    hub_root_resolved = None
            for ancestor in resolved_file.parents:
                if ancestor.name == "exchange" and ancestor.parent != ancestor:
                    is_hub_exchange = hub_root_resolved is not None and ancestor.parent == hub_root_resolved
                    if not is_hub_exchange:
                        try:
                            is_hub_exchange = (ancestor.parent / "shared" / "USER.md").is_file()
                        except OSError:
                            is_hub_exchange = False
                    if is_hub_exchange:
                        exchange_root = _validate_exchange_candidate(
                            ancestor,
                            resolved_file.parent,
                            require_existing_dir=True,
                        )
                    break

    return (
        exchange_root is not None
        and resolved_file != exchange_root
        and resolved_file.is_relative_to(exchange_root)
    )


def _is_verified_assistant_hub_workspace(working_path: Path) -> bool:
    """Return True when working_path belongs to a verified Assistant Hub."""
    try:
        if (working_path / ".agents" / "rules" / "03-handoff.md").is_file():
            return True
    except OSError:
        pass
    parent = working_path.parent
    if parent != working_path:
        try:
            if (parent / "shared" / "USER.md").is_file():
                return True
        except OSError:
            pass
    return False


def _is_inside_detected_hub_shared(target: Path, working_path: Path) -> bool:
    """Return True if target is at or beneath a detected Assistant Hub shared/ directory."""
    hub_candidates: list[Path] = []
    explicit_hub = getattr(config, "ASSISTANT_HUB_ROOT", None)
    if isinstance(explicit_hub, (str, Path)):
        try:
            hub_candidates.append(Path(explicit_hub).resolve())
        except (OSError, ValueError, RuntimeError):
            pass
    if _is_verified_assistant_hub_workspace(working_path) and working_path.parent != working_path:
        hub_candidates.append(working_path.parent)

    for hub_root in hub_candidates:
        shared_dir = hub_root / "shared"
        shared_roots = [shared_dir]
        try:
            shared_roots.append(shared_dir.resolve())
        except (OSError, ValueError, RuntimeError):
            pass
        for sr in shared_roots:
            try:
                if target == sr or target.is_relative_to(sr):
                    return True
            except ValueError:
                pass

    for ancestor in (target, *target.parents):
        if ancestor.name == "shared":
            try:
                if (ancestor / "USER.md").is_file():
                    return True
            except OSError:
                pass

    return False


def _validate_exchange_candidate(
    raw_exchange: Path,
    working_path: Path,
    *,
    require_existing_dir: bool,
) -> Optional[Path]:
    try:
        if raw_exchange.is_symlink() and not raw_exchange.exists():
            logger.warning(
                "Security warning: Broken symbolic link for Exchange Directory rejected: %s",
                raw_exchange,
            )
            return None
        if require_existing_dir and not raw_exchange.exists():
            return None
        resolved_exchange = raw_exchange.resolve()
        if require_existing_dir and not resolved_exchange.is_dir():
            return None
        if raw_exchange.exists() and not resolved_exchange.is_dir():
            logger.warning(
                "Security warning: Exchange Directory path is not a directory: %s",
                resolved_exchange,
            )
            return None
    except (OSError, ValueError, RuntimeError) as exc:
        logger.warning(
            "Security warning: Failed to resolve Exchange Directory %s: %s",
            raw_exchange,
            exc,
        )
        return None

    if config.is_dangerous_system_path(raw_exchange) or config.is_dangerous_system_path(resolved_exchange):
        logger.warning(
            "Security warning: Exchange Directory resolves into protected system root: %s",
            resolved_exchange,
        )
        return None

    if _is_inside_detected_hub_shared(raw_exchange, working_path) or _is_inside_detected_hub_shared(
        resolved_exchange, working_path
    ):
        logger.warning(
            "Security warning: Exchange Directory resolves into Assistant Hub shared/ directory: %s",
            resolved_exchange,
        )
        return None

    return resolved_exchange


def _resolve_safe_exchange_root(working_path: Path) -> Optional[Path]:
    """Resolve the active Exchange Directory via explicit EXCHANGE_DIR or verified hub sibling discovery."""
    explicit_exchange = getattr(config, "EXCHANGE_DIR", None)
    if explicit_exchange is not None:
        if not isinstance(explicit_exchange, (str, Path)):
            logger.warning("Security warning: Invalid config.EXCHANGE_DIR type: %r", explicit_exchange)
            return None
        return _validate_exchange_candidate(
            Path(explicit_exchange),
            working_path,
            require_existing_dir=False,
        )

    if _is_verified_assistant_hub_workspace(working_path) and working_path.parent != working_path:
        sibling_exchange = working_path.parent / "exchange"
        return _validate_exchange_candidate(
            sibling_exchange,
            working_path,
            require_existing_dir=True,
        )

    return None


def resolve_and_validate_artifact_path(
    candidate: str | Path,
    working_dir: str | Path,
    allowed_dirs: Optional[Sequence[str | Path]] = None,
) -> Optional[Path]:
    candidate_str = str(candidate).strip()
    if not candidate_str:
        return None

    if candidate_str.startswith("file://"):
        candidate_str = unquote(urlparse(candidate_str).path).strip()
        if not candidate_str:
            return None

    candidate_str = candidate_str.replace("\\", "/")
    unquoted = unquote(candidate_str)

    if "\x00" in candidate_str or "\x00" in unquoted:
        logger.warning("Security warning: Null byte detected in artifact path: %r", candidate_str)
        return None

    try:
        candidate_path = Path(unquoted)
        working_path = Path(working_dir).resolve()
        raw_candidate = candidate_path if candidate_path.is_absolute() else (working_path / candidate_path)
        if raw_candidate.is_symlink() and not raw_candidate.exists():
            logger.warning(
                "Security warning: Broken symbolic link rejected in artifact path: %s",
                raw_candidate,
            )
            return None
        resolved_path = raw_candidate.resolve()
    except (ValueError, OSError, RuntimeError) as exc:
        logger.warning(
            "Security warning: Failed to resolve artifact path %r: %s",
            candidate_str,
            exc,
        )
        return None

    roots: list[Path] = [working_path]
    try:
        roots.append(config.BRAIN_DIR.resolve())
    except Exception:
        pass

    try:
        ide_brain = (config.USER_HOME_DIR / ".gemini" / "antigravity" / "brain").resolve()
        if ide_brain != config.BRAIN_DIR.resolve():
            roots.append(ide_brain)
    except Exception:
        pass

    if allowed_dirs:
        for ad in allowed_dirs:
            try:
                roots.append(Path(ad).resolve())
            except Exception:
                pass

    is_allowed = False
    for root in roots:
        try:
            if resolved_path.is_relative_to(root):
                is_allowed = True
                break
        except (ValueError, AttributeError):
            pass

    if not is_allowed:
        exchange_root = _resolve_safe_exchange_root(working_path)
        if (
            exchange_root is not None
            and resolved_path != exchange_root
            and resolved_path.is_relative_to(exchange_root)
        ):
            is_allowed = True

    if not is_allowed:
        logger.warning(
            "Security warning: Artifact path escapes allowed directories: %s (raw: %r)",
            resolved_path,
            candidate_str,
        )
        return None

    return resolved_path


QUOTA_EXHAUSTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"resource[_\s-]?(?:has[_\s-]+been[_\s-]+)?exhausted", re.IGNORECASE),
    re.compile(r"quota[_\s:-]+(?:\w+[_\s:-]+){0,3}(?:exceeded|exhausted|limit)", re.IGNORECASE),
    re.compile(r"(?:exceeded|exhausted)\s+(?:\w+\s+){0,3}quota", re.IGNORECASE),
    re.compile(r"(?:insufficient|out[_\s-]+of|no)[_\s-]+quota", re.IGNORECASE),
    re.compile(r"rate[_\s-]?limit(?:[_\s-]?(?:exceeded|reached))?", re.IGNORECASE),
    re.compile(r"too\s+many\s+requests", re.IGNORECASE),
    re.compile(r"(?:error\s+429|code\s*[:=]\s*429|\b429\b|status\s*[:=]\s*429)", re.IGNORECASE),
)


def match_quota_exhaustion_pattern(text: str) -> bool:
    """Matches text against canonical quota exhaustion and rate limit patterns."""
    if not text or not isinstance(text, str):
        return False
    return any(p.search(text) is not None for p in QUOTA_EXHAUSTION_PATTERNS)


def _extract_error_strings(data: Any, depth: int = 0) -> list[str]:
    """Recursively extracts candidate error strings from payloads, dicts, exceptions, and collections."""
    if depth > 5 or data is None:
        return []
    res: list[str] = []
    if isinstance(data, (str, bytes, bytearray)):
        s = data.decode("utf-8", errors="replace") if isinstance(data, (bytes, bytearray)) else data
        res.append(s)
    elif isinstance(data, BaseException):
        res.append(str(data))
        for arg in getattr(data, "args", ()):
            res.extend(_extract_error_strings(arg, depth + 1))
    elif isinstance(data, dict):
        is_success = data.get("status") == "SUCCESS" and not data.get("error")
        for key in (
            "result",
            "error",
            "message",
            "details",
            "reason",
            "status",
            "response",
            "text",
            "detail",
            "description",
        ):
            if key == "response" and is_success:
                continue
            val = data.get(key)
            if val is not None:
                res.extend(_extract_error_strings(val, depth + 1))
    elif isinstance(data, (list, tuple, set)):
        for item in data:
            res.extend(_extract_error_strings(item, depth + 1))
    return res


def is_quota_exhaustion_error(
    error_or_data: Any = None,
    stderr: Optional[str | bytes] = None,
) -> bool:
    """Classifies whether an error payload, message, or stderr indicates quota exhaustion."""
    texts_to_check: list[str] = _extract_error_strings(error_or_data)
    if stderr is not None:
        texts_to_check.extend(_extract_error_strings(stderr))

    for text in texts_to_check:
        if match_quota_exhaustion_pattern(text):
            return True

    return False


async def _safe_sink_status(sink_obj: Any, text: str) -> None:
    """Invokes sink.on_status with error isolation so network exceptions never disrupt execution."""
    if hasattr(sink_obj, "on_status"):
        try:
            status_coro = sink_obj.on_status(text)
            if inspect.isawaitable(status_coro):
                await status_coro
        except Exception as exc:
            logger.warning("ProgressSink.on_status failed: %s", exc)


INVALID_CONVERSATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"conversation[_\s-]+(?:id[_\s-]+)?(?:not[_\s-]+found|invalid|does[_\s-]+not[_\s-]+exist|unknown|purged|stale|missing)",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:not[_\s-]+found|invalid|unknown|stale|purged|missing)[_\s-]+(?:conversation|brain)",
        re.IGNORECASE,
    ),
    re.compile(r"conversation[_\s-].*not[_\s-]+found", re.IGNORECASE),
    re.compile(r"invalid[_\s-]+conversation", re.IGNORECASE),
    re.compile(
        r"brain[_\s-]+(?:directory|dir)?[_\s-]+(?:not[_\s-]+found|purged|deleted|missing|does[_\s-]+not[_\s-]+exist)",
        re.IGNORECASE,
    ),
    re.compile(r"cannot[_\s-]+find[_\s-]+conversation", re.IGNORECASE),
    re.compile(r"no[_\s-]+such[_\s-]+conversation", re.IGNORECASE),
)


def match_invalid_conversation_pattern(text: str) -> bool:
    """Matches text against canonical invalid or stale conversation patterns."""
    if not text or not isinstance(text, str):
        return False
    return any(p.search(text) is not None for p in INVALID_CONVERSATION_PATTERNS)


def is_invalid_conversation_error(
    error_or_data: Any = None,
    stderr: Optional[str | bytes] = None,
) -> bool:
    """Classifies whether an error payload, message, or stderr indicates an invalid or stale conversation ID."""
    texts_to_check: list[str] = _extract_error_strings(error_or_data)
    if stderr is not None:
        texts_to_check.extend(_extract_error_strings(stderr))

    for text in texts_to_check:
        if match_invalid_conversation_pattern(text):
            return True

    return False


def calculate_max_retries(total_accounts: Optional[int | Sequence[Any]] = None) -> int:
    """Calculates the dynamic retry budget bounded by available vault accounts.

    Evaluates max_retries = min(2, max(0, total_accounts - 1)).
    If total_accounts is None, attempts dynamic discovery via agy_switcher.api,
    falling back to 2 if switcher is absent or unconfigured.
    """
    if total_accounts is not None:
        if isinstance(total_accounts, (int, float)):
            count = int(total_accounts)
        elif isinstance(total_accounts, str):
            try:
                count = int(total_accounts)
            except (ValueError, TypeError):
                count = 0
        elif isinstance(total_accounts, (list, tuple, set)):
            count = len(total_accounts)
        elif isinstance(total_accounts, Sequence):
            count = len(total_accounts)
        else:
            count = 0
        return min(2, max(0, count - 1))

    try:
        import agy_switcher.api as switcher_api  # type: ignore[import-untyped,import-not-found]
        summary = switcher_api.get_fleet_quota_summary()
        discovered_count: object = getattr(summary, "total_accounts", None)
        if isinstance(discovered_count, int):
            return min(2, max(0, discovered_count - 1))
    except Exception:
        pass

    return 2


class _CalculateMaxRetriesProtocol(Protocol):
    def __call__(self, total_accounts: Optional[int | Sequence[Any]] = None) -> int: ...


class _CalculateMaxRetriesDescriptor:
    """Descriptor supporting calculate_max_retries on TurnRunner class or instance."""

    @overload
    def __get__(self, instance: None, owner: Any = None) -> _CalculateMaxRetriesProtocol: ...

    @overload
    def __get__(self, instance: "TurnRunner", owner: Any = None) -> _CalculateMaxRetriesProtocol: ...

    def __get__(self, instance: Optional["TurnRunner"], owner: Any = None) -> _CalculateMaxRetriesProtocol:
        def _wrapper(total_accounts: Optional[int | Sequence[Any]] = None) -> int:
            if instance is not None and total_accounts is None:
                return calculate_max_retries(instance.total_accounts)
            return calculate_max_retries(total_accounts)

        _wrapper.__doc__ = calculate_max_retries.__doc__
        return _wrapper


def _get_agy_memory() -> tuple[Any, Any, Any]:
    """Dynamically resolves and soft-imports agy_memory core models and storage."""
    try:
        from agy_memory.core.models import Category, MemoryRecord  # type: ignore[import-untyped,import-not-found]
        from agy_memory.storage.store import MemoryStore  # type: ignore[import-untyped,import-not-found]
        return Category, MemoryRecord, MemoryStore
    except ImportError:
        pass

    try:
        candidate_paths = [
            Path("/srv/agy-workspaces/booster/agy-memory/src"),
            Path(__file__).resolve().parent.parent.parent / "agy-memory" / "src",
        ]
        for p in candidate_paths:
            if p.is_dir() and str(p) not in sys.path:
                sys.path.insert(0, str(p))
                try:
                    from agy_memory.core.models import Category, MemoryRecord  # type: ignore[import-untyped,import-not-found]
                    from agy_memory.storage.store import MemoryStore  # type: ignore[import-untyped,import-not-found]
                    return Category, MemoryRecord, MemoryStore
                except ImportError:
                    continue
    except Exception:
        pass
    return None, None, None


def get_fleet_summary(model: Optional[str] = None) -> Any:
    """Soft-imports agy_switcher.api and queries get_fleet_quota_summary."""
    family = "gemini" if model and "gemini" in model.lower() else ("claude" if model and "claude" in model.lower() else (model or "all"))
    try:
        import agy_switcher.api as switcher_api  # type: ignore[import-untyped,import-not-found]
        return switcher_api.get_fleet_quota_summary(model=family)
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
                    return switcher_api.get_fleet_quota_summary(model=family)
        except Exception as exc:
            logger.warning("Failed to obtain fleet quota summary: %s", exc)
            return None
    except Exception as exc:
        logger.warning("Failed to obtain fleet quota summary: %s", exc)
        return None
    return None


def _extract_account_reset(
    acc_data: dict[str, Any],
    current_time: datetime.datetime,
    target_model: Optional[str] = None,
) -> Optional[tuple[float, str, int]]:
    """Extracts (sort_key_timestamp, time_str, delta_minutes) from account quota dict.

    Returns None if no valid future reset timestamp is found.
    """
    try:
        if not isinstance(acc_data, dict):
            return None

        norm_target = target_model.strip().lower() if target_model else None
        family = "gemini" if norm_target and "gemini" in norm_target else ("claude" if norm_target and "claude" in norm_target else norm_target)

        # If target model subdict exists, inspect it first
        source_dict = acc_data
        if family and family in acc_data and isinstance(acc_data[family], dict):
            source_dict = acc_data[family]
        elif norm_target and norm_target in acc_data and isinstance(acc_data[norm_target], dict):
            source_dict = acc_data[norm_target]

        raw_val = (
            source_dict.get("reset_time")
            or source_dict.get("resetTime")
            or source_dict.get("resets_at")
            or source_dict.get("reset_eta")
            or source_dict.get("reset")
            or acc_data.get("reset_time")
            or acc_data.get("resetTime")
            or acc_data.get("resets_at")
            or acc_data.get("reset_eta")
            or acc_data.get("reset")
        )

        if raw_val is None:
            return None

        # Check for explicit remaining minutes/countdown in dictionary
        explicit_minutes: Optional[int] = None
        for k in ("remaining_minutes", "remaining", "reset_delta", "delta_minutes", "minutes_remaining"):
            val = source_dict.get(k) if k in source_dict else acc_data.get(k)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                if math.isfinite(val):
                    explicit_minutes = max(1, int(round(val)))
                    break
            elif isinstance(val, str) and val.strip():
                m = re.search(r"(\d+)", val)
                if m:
                    explicit_minutes = max(1, int(m.group(1)))
                    break

        time_str: Optional[str] = None
        sort_key: Optional[float] = None
        delta_minutes: Optional[int] = explicit_minutes

        if isinstance(raw_val, datetime.datetime):
            try:
                dt = raw_val.astimezone(datetime.timezone.utc) if raw_val.tzinfo else raw_val.replace(tzinfo=datetime.timezone.utc)
                sort_key = dt.timestamp()
                time_str = dt.strftime("%H:%M")
                if delta_minutes is None:
                    delta_seconds = dt.timestamp() - current_time.timestamp()
                    delta_minutes = max(1, int(round(delta_seconds / 60)))
            except Exception:
                pass
        elif isinstance(raw_val, (int, float)) and not isinstance(raw_val, bool):
            try:
                val_f = float(raw_val)
                if math.isfinite(val_f) and 0 < val_f < 32503680000.0:
                    sort_key = val_f
                    dt = datetime.datetime.fromtimestamp(val_f, tz=datetime.timezone.utc)
                    time_str = dt.strftime("%H:%M")
                    if delta_minutes is None:
                        delta_seconds = val_f - current_time.timestamp()
                        delta_minutes = max(1, int(round(delta_seconds / 60)))
            except Exception:
                pass
        elif isinstance(raw_val, str) and raw_val.strip():
            clean_str = raw_val.strip()
            # Case A: ISO timestamp string
            if "T" in clean_str:
                try:
                    dt = datetime.datetime.fromisoformat(clean_str.replace("Z", "+00:00")).astimezone(datetime.timezone.utc)
                    sort_key = dt.timestamp()
                    time_str = dt.strftime("%H:%M")
                    if delta_minutes is None:
                        delta_seconds = dt.timestamp() - current_time.timestamp()
                        delta_minutes = max(1, int(round(delta_seconds / 60)))
                except Exception:
                    pass

            # Case B: pure numeric string
            if sort_key is None and clean_str.replace(".", "", 1).isdigit():
                try:
                    val_f = float(clean_str)
                    if math.isfinite(val_f) and 0 < val_f < 32503680000.0:
                        sort_key = val_f
                        dt = datetime.datetime.fromtimestamp(val_f, tz=datetime.timezone.utc)
                        time_str = dt.strftime("%H:%M")
                        if delta_minutes is None:
                            delta_seconds = val_f - current_time.timestamp()
                            delta_minutes = max(1, int(round(delta_seconds / 60)))
                except Exception:
                    pass

            # Case C: "14:30 UTC" or "14:30"
            if time_str is None:
                time_match = re.search(r"\b(\d{1,2}):(\d{2})\b", clean_str)
                if time_match:
                    try:
                        time_h = int(time_match.group(1))
                        time_m = int(time_match.group(2))
                        if 0 <= time_h <= 23 and 0 <= time_m <= 59:
                            time_str = f"{time_h:02d}:{time_m:02d}"
                            reset_dt = current_time.replace(hour=time_h, minute=time_m, second=0, microsecond=0)
                            if delta_minutes is None:
                                if reset_dt < current_time:
                                    reset_dt += datetime.timedelta(days=1)
                                delta_seconds = (reset_dt - current_time).total_seconds()
                                delta_minutes = max(1, int(round(delta_seconds / 60)))
                            sort_key = reset_dt.timestamp()
                    except Exception:
                        pass

        if time_str is not None and sort_key is not None and delta_minutes is not None:
            if delta_minutes > 0:
                # Recompute sort_key consistently based on delta_minutes if available
                sort_key = current_time.timestamp() + delta_minutes * 60
                return (sort_key, time_str, delta_minutes)

        return None
    except Exception:
        return None


def format_fleet_exhaustion_message(
    summary: Optional[Any] = None,
    model: Optional[str] = None,
    current_time: Optional[datetime.datetime | float] = None,
    rotation_result: Optional[Any] = None,
) -> str:
    """Formats a user-facing failure response displaying earliest reset ETA.

    Adheres to [PANIC-ESC-003], [PANIC-ERR-003], [PANIC-EDGE-001], [PANIC-EDGE-002].
    """
    default_msg = "⚠️ Seluruh kuota akun sedang habis. Silakan coba kembali dalam beberapa saat atau periksa status dengan /quota."

    try:
        if summary is None:
            summary = get_fleet_summary(model=model)

        curr_dt: datetime.datetime
        if current_time is None:
            summary_ts = getattr(summary, "timestamp", None) if summary is not None else None
            if summary_ts is None and isinstance(summary, dict):
                summary_ts = summary.get("timestamp")
            if isinstance(summary_ts, (int, float)) and not isinstance(summary_ts, bool) and summary_ts > 0:
                try:
                    curr_dt = datetime.datetime.fromtimestamp(float(summary_ts), tz=datetime.timezone.utc)
                except Exception:
                    curr_dt = datetime.datetime.now(datetime.timezone.utc)
            else:
                curr_dt = datetime.datetime.now(datetime.timezone.utc)
        elif isinstance(current_time, (int, float)) and not isinstance(current_time, bool):
            try:
                curr_dt = datetime.datetime.fromtimestamp(float(current_time), tz=datetime.timezone.utc)
            except Exception:
                curr_dt = datetime.datetime.now(datetime.timezone.utc)
        elif isinstance(current_time, datetime.datetime):
            curr_dt = current_time.astimezone(datetime.timezone.utc) if current_time.tzinfo else current_time.replace(tzinfo=datetime.timezone.utc)
        else:
            curr_dt = datetime.datetime.now(datetime.timezone.utc)

        if summary is None:
            logger.warning(
                "Could not calculate numeric reset timestamp from fleet quota summary "
                "(corrupt or empty quota cache); falling back to default message"
            )
            return default_msg

        accounts_map = getattr(summary, "accounts", None)
        if accounts_map is None and isinstance(summary, dict):
            accounts_map = summary.get("accounts")

        if not isinstance(accounts_map, dict) or not accounts_map:
            logger.warning(
                "Fleet quota summary accounts is empty or not a dict "
                "(empty or corrupt quota cache); falling back to default message"
            )
            return default_msg

        earliest_candidate: Optional[tuple[float, str, int]] = None

        for acc_name, acc_data in accounts_map.items():
            if not isinstance(acc_data, dict):
                continue
            extracted = _extract_account_reset(acc_data, current_time=curr_dt, target_model=model)
            if extracted is not None:
                if earliest_candidate is None or extracted[0] < earliest_candidate[0]:
                    earliest_candidate = extracted

        if earliest_candidate is None:
            logger.warning(
                "Could not calculate numeric reset timestamp from fleet quota summary "
                "(corrupt or empty quota cache); falling back to default message"
            )
            return default_msg

        _, time_str, delta_minutes = earliest_candidate

        if delta_minutes < 60:
            countdown_str = f"{delta_minutes} menit lagi"
        else:
            h = delta_minutes // 60
            m = delta_minutes % 60
            countdown_str = f"{h} jam {m} menit lagi" if m > 0 else f"{h} jam lagi"

        return f"⚠️ Seluruh kuota akun sedang dalam masa tunggu. Kuota diperkirakan pulih pada pk {time_str} ({countdown_str})."

    except Exception as exc:
        logger.warning(
            "Could not calculate numeric reset timestamp from fleet quota summary "
            "(corrupt or empty quota cache: %s); falling back to default message",
            exc,
        )
        return default_msg


format_fleet_exhaustion_notice = format_fleet_exhaustion_message


class TurnRunner:
    def __init__(
        self,
        db_path: Optional[Path] = None,
        heartbeat_interval: float = 4.0,
        process_launcher: Optional[Callable[..., Awaitable[asyncio.subprocess.Process]]] = None,
        failover_handler: Optional[Callable[..., Awaitable[Any] | Any]] = None,
        total_accounts: Optional[int | Sequence[Any]] = None,
        retry_delay: float = 0.0,
        panic_handler: Optional[Callable[..., Awaitable[Any] | Any]] = None,
        panic_event_handler: Optional[Callable[..., Awaitable[Any] | Any]] = None,
        memory_db_path: Optional[Path | str] = None,
        memory_store: Optional[Any] = None,
        debounce_window: float = 300.0,
        memory_lock_timeout: float = 5.0,
    ) -> None:
        self.db_path = db_path
        self.heartbeat_interval = heartbeat_interval
        self.process_launcher = process_launcher or asyncio.create_subprocess_exec
        self._launcher = self.process_launcher
        self.failover_handler = failover_handler
        self.total_accounts = total_accounts
        self.retry_delay = retry_delay
        self.panic_handler = panic_handler or panic_event_handler
        self.panic_event_handler = self.panic_handler
        self.memory_db_path = Path(memory_db_path) if memory_db_path is not None else None
        self.memory_store = memory_store
        self.debounce_window = debounce_window
        self.memory_lock_timeout = memory_lock_timeout
        self._active_proc: Optional[asyncio.subprocess.Process] = None
        self._fleet_exhausted: bool = False
        self._panic_message: Optional[str] = None
        self._last_panic_time: Optional[float] = None

    def reset_fleet_exhaustion(self) -> None:
        """Resets the fleet exhaustion state and panic message for subsequent turns."""
        self._fleet_exhausted = False
        self._panic_message = None

    clear_fleet_exhaustion = reset_fleet_exhaustion

    @property
    def active_proc(self) -> Optional[asyncio.subprocess.Process]:
        return self._active_proc

    @active_proc.setter
    def active_proc(self, proc: Optional[asyncio.subprocess.Process]) -> None:
        self._active_proc = proc

    @property
    def fleet_exhausted(self) -> bool:
        return self._fleet_exhausted

    @fleet_exhausted.setter
    def fleet_exhausted(self, val: bool) -> None:
        self._fleet_exhausted = bool(val)

    @property
    def is_fleet_exhausted(self) -> bool:
        return self._fleet_exhausted

    @is_fleet_exhausted.setter
    def is_fleet_exhausted(self, val: bool) -> None:
        self._fleet_exhausted = bool(val)

    calculate_max_retries = _CalculateMaxRetriesDescriptor()
    format_fleet_exhaustion_message = staticmethod(format_fleet_exhaustion_message)
    format_fleet_exhaustion_notice = staticmethod(format_fleet_exhaustion_message)

    @staticmethod
    def is_quota_exhaustion_error(
        error_or_data: Any = None,
        stderr: Optional[str | bytes] = None,
    ) -> bool:
        return is_quota_exhaustion_error(error_or_data, stderr)

    @staticmethod
    def is_invalid_conversation_error(
        error_or_data: Any = None,
        stderr: Optional[str | bytes] = None,
    ) -> bool:
        return is_invalid_conversation_error(error_or_data, stderr)

    def _record_panic_memory(
        self,
        memory_db_path: Optional[Path | str] = None,
        session: Optional[TurnSession] = None,
        debounce_window: Optional[float] = None,
        reference_time: Optional[datetime.datetime] = None,
    ) -> Optional[str]:
        """Inserts a structured Failure Report into agy-memory's SQLite store."""
        target_path: Optional[Path] = None
        if memory_db_path is not None:
            target_path = Path(memory_db_path)
        elif self.memory_db_path is not None:
            target_path = self.memory_db_path
        elif self.memory_store is not None and hasattr(self.memory_store, "db_path"):
            target_path = Path(self.memory_store.db_path)
        else:
            target_path = Path.home() / ".gemini" / "antigravity" / "memory" / "store.db"

        try:
            Category, MemoryRecord, MemoryStore = _get_agy_memory()
        except Exception as exc:
            logger.warning("agy-memory is not installed or importable (%s); skipping failure memory reflection.", exc)
            return None

        if MemoryRecord is None or (MemoryStore is None and self.memory_store is None):
            logger.warning("agy-memory is not installed or importable; skipping failure memory reflection.")
            return None

        cat = Category.FAILURE if Category is not None and hasattr(Category, "FAILURE") else "failure"
        conv_id = session.conversation_id if session and session.conversation_id else ""

        record = MemoryRecord(
            id=uuid.uuid4().hex,
            category=cat,
            confidence=0.9,
            tags=["fleet_exhaustion", "quota", "panic_event"],
            content="[Fleet Quota Exhaustion] All registered vault accounts are exhausted or in cooldown.",
            source_conversation_id=conv_id,
        )

        win = debounce_window if debounce_window is not None else getattr(self, "debounce_window", 300.0)

        # Thread-safe and process-safe serialization for debouncing checks against store.db
        thread_lock = _get_memory_db_lock(target_path)
        with thread_lock:
            lock_fd = None
            if str(target_path) != ":memory:":
                lock_file_path = target_path.parent / f".{target_path.name}.lock"
                try:
                    lock_file_path.parent.mkdir(parents=True, exist_ok=True)
                    lock_fd = open(lock_file_path, "a")
                    fcntl.flock(lock_fd.fileno(), fcntl.LOCK_EX)
                except Exception as exc:
                    logger.debug("Could not obtain file lock on %s: %s", lock_file_path, exc)
                    if lock_fd is not None:
                        try:
                            lock_fd.close()
                        except Exception:
                            pass
                        lock_fd = None

            store = self.memory_store
            should_close = False
            try:
                if store is None:
                    store = MemoryStore(db_path=target_path)
                    should_close = True
                try:
                    rec_id = store.insert(
                        record,
                        debounce_window=win,
                        reference_time=reference_time,
                    )
                except TypeError:
                    rec_id = store.insert(record)
                if rec_id != record.id:
                    logger.info("Debounced Panic Event in agy-memory store (%s): updated existing record id %s", target_path, rec_id)
                else:
                    logger.info("Recorded Panic Event in agy-memory store (%s): record id %s", target_path, rec_id)
                return rec_id
            except (sqlite3.OperationalError, sqlite3.DatabaseError, sqlite3.Error) as exc:
                logger.warning("Failed to record Panic Event to agy-memory store (database locked or error): %s", exc)
                return None
            except Exception as exc:
                logger.warning("Error recording Panic Event to agy-memory: %s", exc)
                return None
            finally:
                if should_close and store is not None and hasattr(store, "close"):
                    try:
                        store.close()
                    except Exception:
                        pass
                if lock_fd is not None:
                    try:
                        fcntl.flock(lock_fd.fileno(), fcntl.LOCK_UN)
                    except Exception:
                        pass
                    try:
                        lock_fd.close()
                    except Exception:
                        pass

    async def trigger_failover(
        self,
        model: Optional[str] = None,
        session: Optional[TurnSession] = None,
    ) -> Any:
        """Initiates in-process failover procedure via soft-import of agy_switcher.api."""
        if self.failover_handler is not None:
            res = self.failover_handler(model=model, session=session)
            if asyncio.iscoroutine(res):
                res = await res
        else:
            family = "gemini" if model and "gemini" in model.lower() else ("claude" if model and "claude" in model.lower() else model)
            try:
                import agy_switcher.api as switcher_api  # type: ignore[import-untyped,import-not-found]
                res = switcher_api.auto_rotate_on_exhaustion(model=family, reload_server=False)
            except ImportError:
                logger.warning("agy_switcher.api not available for auto-rotation")
                res = None

        if res is not None:
            success = getattr(res, "success", None)
            if success is False or (isinstance(res, dict) and res.get("success") is False):
                self._fleet_exhausted = True
                await self.dispatch_panic_event(
                    model=model,
                    session=session,
                    rotation_result=res,
                )
        return res

    async def dispatch_panic_event(
        self,
        model: Optional[str] = None,
        session: Optional[TurnSession] = None,
        rotation_result: Optional[Any] = None,
        sink: Optional[ProgressSink] = None,
        memory_db_path: Optional[Path | str] = None,
        summary: Optional[Any] = None,
        debounce_window: Optional[float] = None,
        reference_time: Optional[datetime.datetime] = None,
    ) -> Any:
        """Triggers the Panic Event escalation protocol upon Fleet Exhaustion."""
        self._fleet_exhausted = True

        now_ts = reference_time.timestamp() if reference_time else time.time()
        win = debounce_window if debounce_window is not None else getattr(self, "debounce_window", 300.0)

        is_debounced_log = False
        target_db_key = str(memory_db_path) if memory_db_path else (str(self.memory_db_path) if self.memory_db_path else "default")
        key = f"{model or 'default'}:{target_db_key}"
        with _LAST_PANIC_DISPATCH_MUTEX:
            last_ts = _LAST_PANIC_DISPATCH.get(key)
            if last_ts is not None and win > 0 and (now_ts - last_ts) < win:
                is_debounced_log = True
            else:
                _LAST_PANIC_DISPATCH[key] = now_ts
                self._last_panic_time = now_ts

        if is_debounced_log:
            logger.info(
                "Fleet Exhaustion panic event debounced for model %r: active cooldown within %.1fs window.",
                model,
                win,
            )
        else:
            logger.warning(
                "Fleet Exhaustion declared for model %r: all accounts exhausted or in cooldown. Triggering Panic Event escalation protocol.",
                model,
            )

        handler = getattr(self, "panic_handler", None) or getattr(self, "panic_event_handler", None)
        if handler is not None:
            res = handler(model=model, session=session, rotation_result=rotation_result)
            if asyncio.iscoroutine(res):
                res = await res
            if res is not None:
                if isinstance(res, str):
                    self._panic_message = res
                return res

        # 1. Record Failure Report into agy-memory store with timeout guard
        lock_timeout = getattr(self, "memory_lock_timeout", 5.0)
        try:
            if lock_timeout and lock_timeout > 0:
                await asyncio.wait_for(
                    asyncio.to_thread(
                        self._record_panic_memory,
                        memory_db_path=memory_db_path,
                        session=session,
                        debounce_window=debounce_window,
                        reference_time=reference_time,
                    ),
                    timeout=lock_timeout,
                )
            else:
                self._record_panic_memory(
                    memory_db_path=memory_db_path,
                    session=session,
                    debounce_window=debounce_window,
                    reference_time=reference_time,
                )
        except (asyncio.TimeoutError, TimeoutError):
            logger.warning(
                "Timeout guard triggered: agy-memory store insertion timed out after %.2fs (database is locked or slow).",
                lock_timeout,
            )
        except (sqlite3.OperationalError, sqlite3.DatabaseError, sqlite3.Error) as exc:
            logger.warning(
                "Failed to record Panic Event to agy-memory store (database locked or error): %s",
                exc,
            )
        except Exception as exc:
            logger.warning("Error recording Panic Event to agy-memory: %s", exc)

        # 2. Format polite user message displaying earliest reset ETA
        msg = self.format_fleet_exhaustion_notice(summary=summary, model=model, rotation_result=rotation_result)
        self._panic_message = msg
        return msg

    def _kill_process_group(self, pid: int, sig: signal.Signals) -> None:
        try:
            os.killpg(pid, sig)
        except (ProcessLookupError, Exception):
            pass

    async def _cleanup_process(self, proc: Optional[asyncio.subprocess.Process]) -> None:
        if proc is None:
            return
        try:
            if proc.returncode is None:
                self._kill_process_group(proc.pid, signal.SIGTERM)
                try:
                    await asyncio.wait_for(asyncio.shield(proc.wait()), timeout=1.5)
                except (asyncio.TimeoutError, asyncio.CancelledError, ProcessLookupError, Exception):
                    self._kill_process_group(proc.pid, signal.SIGKILL)
                    try:
                        with contextlib.suppress(asyncio.CancelledError, ProcessLookupError, Exception):
                            await asyncio.wait_for(asyncio.shield(proc.wait()), timeout=1.5)
                    except Exception:
                        pass

            transport = getattr(proc, "_transport", None)
            if transport and not transport.is_closing():
                try:
                    res = transport.close()
                    if asyncio.iscoroutine(res):
                        await res
                except Exception:
                    pass
        except Exception as exc:
            logger.debug("Error during process cleanup: %s", exc)

    async def run_turn(
        self,
        prompt: str,
        session: TurnSession | dict[str, Any],
        sink: ProgressSink,
        cwd: Optional[str | Path] = None,
        model: Optional[str] = None,
        timeout: float = 600.0,
        max_total_timeout: float = 1800.0,
        effort: Optional[str] = None,
        suppress_sink_terminal: bool = False,
    ) -> TurnResult:
        if isinstance(session, dict):
            chat_id = session.get("chat_id", 0)
            thread_id = session.get("thread_id", 0)
            sess = TurnSession.from_dict(session, chat_id=chat_id, thread_id=thread_id)
        else:
            sess = session

        effective_sink: ProgressSink = sink if sink is not None else InMemoryProgressSink()
        sink = effective_sink

        raw_workspace = str(cwd or sess.workspace_path or "").strip()
        selected_model = model or sess.model or config.DEFAULT_MODEL
        raw_cid = getattr(sess, "conversation_id", None)
        current_conv_id = (
            raw_cid.strip()
            if isinstance(raw_cid, str) and raw_cid.strip()
            else None
        )
        sess.conversation_id = current_conv_id

        raw_effort = effort or sess.effort
        if isinstance(raw_effort, str):
            clean_effort = raw_effort.strip().lower()
            if clean_effort not in config.ALLOWED_EFFORTS:
                raw_effort = None
        else:
            raw_effort = None

        if (not raw_effort or not raw_workspace) and sess.chat_id is not None:
            try:
                topic_rec = await db.get_topic(
                    sess.chat_id, sess.thread_id, db_path=self.db_path
                )
                if topic_rec:
                    if not raw_effort:
                        raw_effort = topic_rec.get("effort")
                    if not raw_workspace:
                        raw_ws = topic_rec.get("workspace_path")
                        if raw_ws:
                            raw_workspace = str(raw_ws).strip()
            except Exception as e:
                logger.warning(
                    "Database error fetching topic record for chat %s thread %s: %s",
                    sess.chat_id,
                    sess.thread_id,
                    e,
                )

        if isinstance(raw_effort, str):
            clean_effort = raw_effort.strip().lower()
            selected_effort = (
                clean_effort
                if clean_effort in config.ALLOWED_EFFORTS
                else getattr(config, "DEFAULT_EFFORT", "medium")
            )
        else:
            selected_effort = getattr(config, "DEFAULT_EFFORT", "medium")

        sess.effort = selected_effort

        project_root = Path(config.PROJECT_DIR).resolve()
        target_dir: Optional[Path] = None
        containment_err: Optional[str] = None
        permission_err: Optional[str] = None
        missing_err: Optional[str] = None

        if raw_workspace.startswith("file://"):
            raw_workspace = raw_workspace[7:]

        raw_ws_cand: Optional[Path] = None
        if raw_workspace:
            try:
                raw_ws_cand = Path(raw_workspace).resolve()
            except PermissionError as exc:
                permission_err = str(exc)
            except Exception:
                raw_ws_cand = None

        if not raw_workspace or (raw_ws_cand is not None and raw_ws_cand == project_root):
            # [EDGE-TURN-BIND-01]: Default Home Anchor or unbound Topic continues executing inside PROJECT_DIR
            target_dir = project_root
            workspace = str(project_root)
        elif raw_ws_cand is not None and raw_ws_cand.exists() and not raw_ws_cand.is_dir():
            # [ERR-TURN-BIND-01]: Bound directory replaced by regular file
            missing_err = (
                f"Bound workspace directory '{raw_ws_cand}' does not exist or is not a directory. "
                f"Use '/bind {raw_workspace} --create' to create it, or '/bind default' to reset to default workspace."
            )
        elif getattr(config, "LOCK_SINGLE_PROJECT", False):
            if raw_ws_cand is not None and raw_ws_cand.is_dir() and (
                raw_ws_cand == project_root or raw_ws_cand.is_relative_to(project_root)
            ):
                target_dir = raw_ws_cand
                workspace = str(target_dir)
            else:
                workspace = str(project_root)
                target_dir = project_root
        else:
            from .workspace import resolve_workspace_target, WorkspaceContainmentError

            try:
                resolved_ws = resolve_workspace_target(raw_workspace)
                target_dir = resolved_ws.path
                workspace = str(target_dir)
                if not target_dir.exists() or not target_dir.is_dir():
                    missing_err = (
                        f"Bound workspace directory '{target_dir}' does not exist or is not a directory. "
                        f"Use '/bind {raw_workspace} --create' to create it, or '/bind default' to reset to default workspace."
                    )
            except WorkspaceContainmentError as exc:
                if "is not a directory" in str(exc).lower():
                    missing_err = (
                        f"Bound workspace directory '{raw_workspace}' does not exist or is not a directory. "
                        f"Use '/bind {raw_workspace} --create' to create it, or '/bind default' to reset to default workspace."
                    )
                else:
                    containment_err = str(exc)
            except PermissionError as exc:
                permission_err = str(exc)
            except Exception as exc:
                containment_err = str(exc)

        if containment_err is None and permission_err is None and missing_err is None and target_dir is not None:
            try:
                if not os.access(target_dir, os.R_OK | os.X_OK):
                    permission_err = f"Lacks directory read/execute permissions: {target_dir}"
                else:
                    with os.scandir(target_dir):
                        pass
            except PermissionError as exc:
                permission_err = str(exc)
            except OSError as exc:
                if getattr(exc, "errno", None) in (errno.EACCES, errno.EPERM):
                    permission_err = str(exc)

        async def _safe_clear_sink_reaction() -> None:
            bot = getattr(sink, "bot", None)
            chat_id = getattr(sink, "chat_id", None)
            user_msg_id = getattr(sink, "user_message_id", None)
            if bot is not None and chat_id is not None and user_msg_id is not None:
                with contextlib.suppress(Exception):
                    from .presentation import set_reaction
                    await set_reaction(bot, chat_id, user_msg_id, None)

        if containment_err is not None:
            err_msg = f"Security rejection: workspace path '{raw_workspace}' escaped containment: {containment_err}"
            logger.error(
                "Security alert: topic workspace containment violation for chat %s thread %s: %s",
                sess.chat_id,
                sess.thread_id,
                containment_err,
            )
            if not suppress_sink_terminal and hasattr(sink, "on_error"):
                await sink.on_error(err_msg)
            await _safe_clear_sink_reaction()
            return TurnResult(
                conversation_id=sess.conversation_id,
                final_text=err_msg,
                artifacts=[],
                last_synced_step_index=sess.last_synced_step_index,
                is_error=True,
            )

        if permission_err is not None:
            err_msg = f"Permission error accessing workspace directory '{raw_workspace}': {permission_err}"
            logger.error(
                "Security alert: topic workspace lacks directory read/execute permissions for chat %s thread %s: %s",
                sess.chat_id,
                sess.thread_id,
                permission_err,
            )
            if not suppress_sink_terminal and hasattr(sink, "on_error"):
                await sink.on_error(err_msg)
            await _safe_clear_sink_reaction()
            return TurnResult(
                conversation_id=sess.conversation_id,
                final_text=err_msg,
                artifacts=[],
                last_synced_step_index=sess.last_synced_step_index,
                is_error=True,
            )

        if missing_err is not None:
            logger.error("Workspace directory invalid or missing for turn: %s", missing_err)
            if not suppress_sink_terminal and hasattr(sink, "on_error"):
                await sink.on_error(missing_err)
            await _safe_clear_sink_reaction()
            return TurnResult(
                conversation_id=sess.conversation_id,
                final_text=missing_err,
                artifacts=[],
                last_synced_step_index=sess.last_synced_step_index,
                is_error=True,
            )

        cwd_str = workspace
        if cwd_str.startswith("file://"):
            cwd_str = cwd_str[7:]
        target_dir = Path(cwd_str).resolve()
        if target_dir == project_root or target_dir.exists():
            target_dir.mkdir(parents=True, exist_ok=True)
        working_dir = str(target_dir)
        sess.workspace_path = working_dir

        await sink.on_heartbeat()

        collected_artifacts: set[str] = set()
        delivered_milestones: list[str] = list(sess.delivered_milestones or [])
        final_content = ""
        current_step_text = ""
        is_error = False
        quota_exhausted = False
        rotation_result: Optional[Any] = None
        is_fleet_exhausted = False
        self._fleet_exhausted = False
        self._panic_message = None
        forwarded_artifacts: set[str] = set()
        max_step_index = sess.last_synced_step_index
        candidate_artifacts: set[Path] = set()
        if getattr(sess, "artifacts", None):
            for art in sess.artifacts:
                if art and isinstance(art, (str, Path)):
                    p = resolve_and_validate_artifact_path(art, working_dir)
                    if p is not None and is_deliverable_artifact(p, working_dir=working_dir):
                        candidate_artifacts.add(p)

        last_action_name = ""
        last_status_text = ""

        async def _forward_artifact(raw_path: str | Path) -> None:
            str_path = str(raw_path).strip()
            if not str_path or str_path in forwarded_artifacts:
                return
            p = resolve_and_validate_artifact_path(str_path, working_dir)
            if p is None:
                return
            if str(p) in forwarded_artifacts:
                forwarded_artifacts.add(str_path)
                return
            try:
                if not p.is_file():
                    logger.warning("Advisory warning: Artifact file not found on disk: %s", p)
                    return
                if p.stat().st_size == 0:
                    logger.warning("Advisory notice: Skipping 0-byte empty artifact file: %s", p)
                    return
            except (PermissionError, OSError) as exc:
                logger.warning("Filesystem error inspecting artifact %s: %s", p, exc)
                return
            collected_artifacts.add(str(p))
            guessed_type, _ = mimetypes.guess_type(str(p))
            mime_type = guessed_type or "application/octet-stream"
            try:
                res = await sink.on_artifact(p, mime_type)
                if res is not False:
                    forwarded_artifacts.add(str(p))
                    forwarded_artifacts.add(str_path)
            except (PermissionError, OSError) as exc:
                logger.warning("Filesystem error delivering artifact %s: %s", p, exc)
            except Exception as exc:
                logger.warning("Failed to deliver artifact %s: %s", p, exc)

        async def _heartbeat_worker():
            try:
                while True:
                    await asyncio.sleep(self.heartbeat_interval)
                    await sink.on_heartbeat()
            except asyncio.CancelledError:
                pass

        heartbeat_task = asyncio.create_task(_heartbeat_worker())

        mapped_model = agentapi.map_model(selected_model)
        project_id = agentapi.get_or_create_project_id(working_dir)

        cmd = [
            str(config.AGY_BIN),
            "-p", prompt,
            "--model", mapped_model,
        ]
        if agentapi.model_supports_effort(mapped_model):
            cmd.extend(["--effort", selected_effort])
        cmd.extend([
            "--print-timeout", "0",
            "--output-format", "stream-json",
            "--dangerously-skip-permissions",
            "--add-dir", working_dir,
            "--project", project_id,
        ])
        if current_conv_id:
            cmd.extend(["--conversation", current_conv_id])

        env = agentapi.get_antigravity_env(workspace_path=working_dir)

        proc = None
        stderr_drain_task = None
        stderr_chunks = []

        try:
            proc = await self.process_launcher(
                *cmd,
                cwd=working_dir,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=10 * 1024 * 1024,
                preexec_fn=_preexec_setup
            )
            self._active_proc = proc

            async def _drain_stderr():
                try:
                    while True:
                        chunk = await proc.stderr.read(4096)
                        if not chunk:
                            break
                        stderr_chunks.append(chunk)
                except Exception:
                    pass

            stderr_drain_task = asyncio.create_task(_drain_stderr())

            start_time = time.monotonic()
            last_activity_time = start_time

            while True:
                now = time.monotonic()
                time_since_activity = now - last_activity_time
                total_elapsed = now - start_time

                if time_since_activity >= timeout:
                    is_error = True
                    idle_mins = int(timeout // 60)
                    notice = f"_[⚠️ Output terhenti karena tidak ada aktivitas selama {idle_mins} menit]_"
                    final_content = f"{clean_agent_response(final_content)}\n\n{notice}" if final_content else notice
                    break

                if total_elapsed >= max_total_timeout:
                    is_error = True
                    total_mins = int(max_total_timeout // 60)
                    notice = f"_[⚠️ Output terpotong karena batas waktu total {total_mins} menit terlampaui]_"
                    final_content = f"{clean_agent_response(final_content)}\n\n{notice}" if final_content else notice
                    break

                wait_timeout = min(timeout - time_since_activity, max_total_timeout - total_elapsed)
                try:
                    line = await asyncio.wait_for(proc.stdout.readline(), timeout=max(0.005, wait_timeout))
                except asyncio.TimeoutError:
                    continue

                if not line:
                    break

                last_activity_time = time.monotonic()

                line_str = line.decode("utf-8", errors="replace").strip()
                if not line_str:
                    continue

                try:
                    data = json.loads(line_str)
                    if not isinstance(data, dict):
                        continue
                except json.JSONDecodeError:
                    # Silently skip malformed or truncated stream lines; quota
                    # detection still fires post-exit via returncode + stderr.
                    continue

                event_type = data.get("event")

                if event_type == "init":
                    raw_init_cid = data.get("conversation_id")
                    cid = (
                        raw_init_cid.strip()
                        if isinstance(raw_init_cid, str) and raw_init_cid.strip()
                        else None
                    )
                    if cid and cid != current_conv_id:
                        current_conv_id = cid
                        sess.conversation_id = cid
                        if sess.thread_id is not None:
                            await db.update_conversation_id(
                                sess.chat_id, sess.thread_id, cid, db_path=self.db_path
                            )

                elif event_type == "step_update":
                    su = data.get("step_update") if isinstance(data.get("step_update"), dict) else {}

                    try:
                        step_idx = int(su.get("step_index", -1))
                        if step_idx >= 0:
                            max_step_index = max(max_step_index, step_idx)
                    except (ValueError, TypeError):
                        pass

                    step_type = su.get("step_type")
                    state = su.get("state")
                    tool_name = su.get("tool_name", "") or ""
                    tool_info = su.get("tool_info") if isinstance(su.get("tool_info"), dict) else {}
                    effective_tool = tool_name or tool_info.get("name") or ""
                    if effective_tool in ARTIFACT_TOOLS and state in ("DONE", None):
                        params = (
                            tool_info.get("parameters")
                            if isinstance(tool_info.get("parameters"), dict)
                            else (su.get("parameters") if isinstance(su.get("parameters"), dict) else {})
                        )
                        candidate_str = extract_artifact_candidate_path(params)
                        if candidate_str:
                            resolved_file = resolve_and_validate_artifact_path(candidate_str, working_dir)
                            if resolved_file is not None and is_deliverable_artifact(
                                resolved_file, params, working_dir=working_dir
                            ):
                                candidate_artifacts.add(resolved_file)
                                await _forward_artifact(resolved_file)

                    if step_type == "tool" and state == "ACTIVE":
                        display_name = agentapi.TOOL_NAME_MAP.get(tool_name, tool_name or "Working")
                        if display_name != last_action_name:
                            last_action_name = display_name
                            last_status_text = ""
                            status_text = f"⚙️ Running: `{display_name}`..."
                            await _safe_sink_status(sink, status_text)

                    elif step_type in ("thinking", "thought") or su.get("thinking"):
                        raw_thinking = su.get("thinking") or su.get("text_delta", "")
                        transient_status = extract_transient_status(f"<thinking>{raw_thinking}</thinking>")
                        if transient_status and transient_status != last_status_text:
                            last_status_text = transient_status
                            await _safe_sink_status(sink, transient_status)

                    elif step_type == "agent_response":
                        delta = su.get("text_delta", "")
                        if delta:
                            current_step_text += delta
                            final_content += delta
                            transient_status = extract_transient_status(current_step_text)
                            if transient_status and transient_status != last_status_text:
                                last_status_text = transient_status
                                await _safe_sink_status(sink, transient_status)

                        if state == "DONE":
                            transient_status = extract_transient_status(current_step_text)
                            if transient_status and transient_status != last_status_text:
                                last_status_text = transient_status
                                await _safe_sink_status(sink, transient_status)

                            cleaned_milestone = clean_agent_response(current_step_text)
                            if cleaned_milestone:
                                last_status_text = ""
                                ok = True
                                if hasattr(sink, "on_milestone"):
                                    m_res = await sink.on_milestone(cleaned_milestone)
                                    if m_res is False:
                                        ok = False
                                if ok:
                                    delivered_milestones.append(cleaned_milestone)
                            current_step_text = ""

                elif event_type == "result":
                    res = data.get("result") if isinstance(data.get("result"), dict) else {}
                    raw_res_cid = res.get("conversation_id")
                    cid = (
                        raw_res_cid.strip()
                        if isinstance(raw_res_cid, str) and raw_res_cid.strip()
                        else current_conv_id
                    )
                    if cid and cid != current_conv_id:
                        current_conv_id = cid
                        sess.conversation_id = cid
                        if sess.thread_id is not None:
                            await db.update_conversation_id(
                                sess.chat_id, sess.thread_id, cid, db_path=self.db_path
                            )
                    res_artifacts = res.get("artifacts")
                    if isinstance(res_artifacts, list):
                        for art in res_artifacts:
                            if art and isinstance(art, (str, Path)):
                                resolved_file = resolve_and_validate_artifact_path(art, working_dir)
                                if resolved_file is not None and is_deliverable_artifact(
                                    resolved_file, working_dir=working_dir
                                ):
                                    candidate_artifacts.add(resolved_file)
                    resp_text = res.get("response", "")
                    status = res.get("status", "SUCCESS")
                    err_msg = res.get("error", "")

                    has_resp_text = bool(resp_text and resp_text.strip())
                    is_quota = is_quota_exhaustion_error(data) or is_quota_exhaustion_error(res) or is_quota_exhaustion_error(err_msg)
                    if is_quota:
                        is_error = True
                        quota_exhausted = True
                        error_details = (
                            err_msg
                            if isinstance(err_msg, str) and err_msg.strip()
                            else (resp_text if has_resp_text else "Quota limit exhausted.")
                        )
                        rotation_result = await self.trigger_failover(model=selected_model, session=sess)
                        if self._fleet_exhausted:
                            is_fleet_exhausted = True
                        if final_content and not final_content.endswith(f"`{error_details}`"):
                            final_content = clean_agent_response(final_content)
                            final_content += f"\n\n⚠️ **Agent Error:** `{error_details}`"
                        else:
                            final_content = f"⚠️ Agent execution failed: `{error_details}`"
                    elif not has_resp_text and (status == "ERROR" or err_msg):
                        is_error = True
                        error_details = err_msg or "Internal agent execution error."
                        if final_content:
                            final_content = clean_agent_response(final_content)
                            final_content += f"\n\n⚠️ **Agent Error:** `{error_details}`"
                        else:
                            final_content = f"⚠️ Agent execution failed: `{error_details}`"
                    elif resp_text:
                        final_content = clean_agent_response(resp_text)
                    else:
                        final_content = clean_agent_response(final_content)

                    break

                elif (
                    event_type == "error"
                    or (event_type is None and "error" in data)
                    or ("error" in data and not event_type)
                    or is_quota_exhaustion_error(data)
                ):
                    err_obj = data.get("error") if "error" in data else data
                    if isinstance(err_obj, dict):
                        err_msg = (
                            err_obj.get("message")
                            or err_obj.get("error")
                            or err_obj.get("details")
                            or err_obj.get("reason")
                            or str(err_obj)
                        )
                    elif isinstance(err_obj, str):
                        err_msg = err_obj
                    else:
                        err_msg = str(err_obj)

                    is_quota = is_quota_exhaustion_error(data) or is_quota_exhaustion_error(err_msg)
                    is_error = True
                    if is_quota:
                        quota_exhausted = True
                        error_details = (
                            err_msg
                            if isinstance(err_msg, str) and err_msg.strip()
                            else "Resource has been exhausted"
                        )
                        rotation_result = await self.trigger_failover(model=selected_model, session=sess)
                        if self._fleet_exhausted:
                            is_fleet_exhausted = True
                        if final_content and not final_content.endswith(f"`{error_details}`"):
                            final_content = clean_agent_response(final_content)
                            final_content += f"\n\n⚠️ **Agent Error:** `{error_details}`"
                        else:
                            final_content = f"⚠️ Agent execution failed: `{error_details}`"
                    else:
                        error_details = (
                            err_msg
                            if isinstance(err_msg, str) and err_msg.strip()
                            else "Internal agent execution error."
                        )
                        if final_content:
                            final_content = clean_agent_response(final_content)
                            final_content += f"\n\n⚠️ **Agent Error:** `{error_details}`"
                        else:
                            final_content = f"⚠️ Agent execution failed: `{error_details}`"

                    break

        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("TurnRunner encountered error during execution: %s", exc)
            final_content = str(exc)
            is_error = True
        finally:
            heartbeat_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat_task

            if proc is not None:
                await self._cleanup_process(proc)
                if self._active_proc is proc:
                    self._active_proc = None

            if stderr_drain_task:
                stderr_drain_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await stderr_drain_task

        if max_step_index > sess.last_synced_step_index and sess.thread_id is not None:
            try:
                await db.update_last_synced_step(sess.chat_id, sess.thread_id, max_step_index, db_path=self.db_path)
                sess.last_synced_step_index = max_step_index
            except Exception as e:
                logger.debug(
                    "Could not update last_synced_step for chat %d thread %d: %s", sess.chat_id, sess.thread_id, e
                )

        stderr_out = b"".join(stderr_chunks).decode("utf-8", errors="replace").strip()
        if not quota_exhausted and proc and proc.returncode is not None and proc.returncode != 0:
            if is_quota_exhaustion_error(error_or_data=final_content, stderr=stderr_out):
                quota_exhausted = True
                rotation_result = await self.trigger_failover(model=selected_model, session=sess)
                if self._fleet_exhausted:
                    is_fleet_exhausted = True
            else:
                logger.warning(
                    "Subprocess exited with code %s (stderr length: %d bytes); no quota keywords detected, treating as abnormal exit without rotation.",
                    proc.returncode,
                    len(stderr_out),
                )

        if proc and proc.returncode is not None and proc.returncode != 0 and not is_error:
            is_error = True
            err_details = stderr_out or f"Exited with code {proc.returncode}"
            clean_resp = clean_agent_response(final_content)
            if clean_resp:
                final_content = f"{clean_resp}\n\n⚠️ _[Eksekusi terhenti dengan kode {proc.returncode}: {err_details[:400]}]_"
            else:
                final_content = f"⚠️ Eksekusi agent terhenti dengan kode {proc.returncode}.\n`{err_details[:500]}`"

        if delivered_milestones:
            clean_final = final_content.replace("\r\n", "\n").strip()
            for m in delivered_milestones:
                clean_m = m.replace("\r\n", "\n").strip()
                if clean_final.startswith(clean_m):
                    clean_final = clean_final[len(clean_m) :].strip()
                elif clean_m in clean_final:
                    clean_final = clean_final.replace(clean_m, "", 1).strip()
            clean_final = re.sub(r"\n{3,}", "\n\n", clean_final).strip()
            final_content = clean_final

        if not suppress_sink_terminal:
            if is_error:
                await sink.on_error(final_content or "Agent execution failed.")
            else:
                for cand_path in sorted(candidate_artifacts):
                    if str(cand_path) not in forwarded_artifacts:
                        await _forward_artifact(cand_path)

                verified_artifacts: list[str] = []
                for art_str in sorted(collected_artifacts):
                    art_path = Path(art_str)
                    try:
                        if not art_path.is_file():
                            logger.warning("Advisory warning: Artifact file not found on disk at completion: %s", art_path)
                        elif art_path.stat().st_size == 0:
                            logger.warning("Advisory notice: Skipping 0-byte empty artifact file at completion: %s", art_path)
                        else:
                            verified_artifacts.append(art_str)
                    except (PermissionError, OSError) as exc:
                        logger.warning("Filesystem error inspecting artifact %s: %s", art_path, exc)

                collected_artifacts = set(verified_artifacts)
                sess.artifacts = list(verified_artifacts)

                await sink.on_complete(final_content, list(verified_artifacts))
        else:
            verified_artifacts = []
            for art_str in sorted(collected_artifacts):
                art_path = Path(art_str)
                try:
                    if art_path.is_file() and art_path.stat().st_size > 0:
                        verified_artifacts.append(art_str)
                except (PermissionError, OSError):
                    pass
            collected_artifacts = set(verified_artifacts)
            sess.artifacts = list(verified_artifacts)

        sess.delivered_milestones = list(delivered_milestones)

        if is_fleet_exhausted or self._fleet_exhausted:
            is_fleet_exhausted = True
            if self._panic_message:
                final_content = self._panic_message
            else:
                final_content = self.format_fleet_exhaustion_notice(
                    model=selected_model,
                    rotation_result=rotation_result,
                )

        return TurnResult(
            conversation_id=current_conv_id,
            final_text=final_content,
            artifacts=list(sorted(collected_artifacts)),
            last_synced_step_index=max_step_index,
            is_error=is_error,
            is_quota_exhausted=quota_exhausted,
            delivered_milestones=tuple(delivered_milestones),
            is_fleet_exhausted=is_fleet_exhausted,
            rotation_result=rotation_result,
        )

    async def run_turn_with_failover(
        self,
        prompt: str,
        session: TurnSession | dict[str, Any],
        sink: Optional[ProgressSink] = None,
        cwd: Optional[str | Path] = None,
        model: Optional[str] = None,
        timeout: float = 600.0,
        max_total_timeout: float = 1800.0,
        effort: Optional[str] = None,
        max_retries: Optional[int] = None,
        total_accounts: Optional[int | Sequence[Any]] = None,
        retry_delay: Optional[float] = None,
        retry_pause: Optional[float] = None,
    ) -> TurnResult:
        """Executes a turn with automatic failover retry loop upon quota exhaustion."""
        sess: TurnSession
        if isinstance(session, dict):
            chat_id = session.get("chat_id", 0)
            thread_id = session.get("thread_id", 0)
            sess = TurnSession.from_dict(session, chat_id=chat_id, thread_id=thread_id)
        else:
            sess = session

        raw_cid = getattr(sess, "conversation_id", None)
        if isinstance(raw_cid, str):
            clean_cid = raw_cid.strip()
            sess.conversation_id = clean_cid if clean_cid else None
        else:
            sess.conversation_id = None

        if isinstance(session, dict) and sess.conversation_id != session.get("conversation_id"):
            session["conversation_id"] = sess.conversation_id

        effective_sink: ProgressSink = sink if sink is not None else InMemoryProgressSink()

        effective_accounts = (
            total_accounts
            if total_accounts is not None
            else getattr(self, "total_accounts", None)
        )
        effective_max_retries: int
        if max_retries is not None:
            if effective_accounts is not None:
                effective_max_retries = min(
                    max_retries, self.calculate_max_retries(effective_accounts)
                )
            else:
                effective_max_retries = max(0, max_retries)
        else:
            effective_max_retries = self.calculate_max_retries(effective_accounts)

        effective_delay = retry_delay if retry_delay is not None else (retry_pause if retry_pause is not None else self.retry_delay)

        def _sync_dict_session(target_result: TurnResult) -> None:
            if isinstance(session, dict):
                session_cid = target_result.conversation_id or sess.conversation_id
                if session_cid:
                    session["conversation_id"] = session_cid
                session["last_synced_step_index"] = target_result.last_synced_step_index
                session["artifacts"] = list(target_result.artifacts)
                session["delivered_milestones"] = list(target_result.delivered_milestones)

        self.reset_fleet_exhaustion()
        attempt = 0
        try:
            while True:
                result = await self.run_turn(
                    prompt=prompt,
                    session=sess,
                    sink=effective_sink,
                    cwd=cwd,
                    model=model,
                    timeout=timeout,
                    max_total_timeout=max_total_timeout,
                    effort=effort,
                    suppress_sink_terminal=True,
                )

                # Preserve conversation_id and delivered milestones immediately upon turn completion/failure
                if result.conversation_id and isinstance(result.conversation_id, str) and result.conversation_id.strip():
                    sess.conversation_id = result.conversation_id.strip()
                if result.delivered_milestones:
                    sess.delivered_milestones = list(result.delivered_milestones)

                # Fleet exhaustion check: abort failover retry loop immediately
                if result.is_fleet_exhausted or self._fleet_exhausted:
                    logger.warning(
                        "Fleet exhaustion declared for chat %s thread %s; aborting retry loop immediately.",
                        sess.chat_id,
                        sess.thread_id,
                    )
                    _sync_dict_session(result)
                    if hasattr(effective_sink, "on_error"):
                        await effective_sink.on_error(result.final_text or "Fleet exhaustion.")
                    return result

                # [RETRY-EDGE-001]: Stale conversation ID recovery if brain directory was deleted/purged.
                if result.is_error and is_invalid_conversation_error(result.final_text) and (sess.conversation_id or result.conversation_id):
                    stale_id = sess.conversation_id or result.conversation_id
                    logger.warning(
                        "Stale conversation ID %r detected (conversation not found / brain directory purged); "
                        "clearing conversation_id and launching fresh conversation turn.",
                        stale_id,
                    )
                    sess.conversation_id = None
                    sess.last_synced_step_index = 0
                    if isinstance(session, dict):
                        session["conversation_id"] = None
                        session["last_synced_step_index"] = 0
                    if sess.thread_id is not None:
                        try:
                            await db.update_conversation_id(
                                sess.chat_id, sess.thread_id, None, db_path=self.db_path
                            )
                            await db.update_last_synced_step(
                                sess.chat_id, sess.thread_id, 0, db_path=self.db_path
                            )
                        except Exception as exc:
                            logger.debug("Failed to clear conversation_id / reset step in db: %s", exc)
                    continue

                # If the turn succeeded, or did not fail due to quota exhaustion:
                if not result.is_quota_exhausted or not result.is_error:
                    _sync_dict_session(result)
                    if result.is_error:
                        if hasattr(effective_sink, "on_error"):
                            await effective_sink.on_error(result.final_text or "Agent execution failed.")
                    else:
                        if hasattr(effective_sink, "on_complete"):
                            await effective_sink.on_complete(result.final_text, list(result.artifacts))
                    return result

                # Quota exhausted: check if budget is reached
                if attempt >= effective_max_retries:
                    if effective_max_retries == 0:
                        # [RETRY-ERR-002]: Single-account vault — no standby accounts available.
                        logger.warning(
                            "No alternative accounts in vault (total_accounts=%r, max_retries=0). "
                            "Halting immediately without retry.",
                            effective_accounts,
                        )
                        no_alt_msg = (
                            "⚠️ Tidak ada akun cadangan yang tersedia di vault. "
                            "Tidak ada akun alternatif yang terdaftar — failover tidak dapat dilakukan."
                        )
                        _sync_dict_session(result)
                        if hasattr(effective_sink, "on_error"):
                            await effective_sink.on_error(no_alt_msg)
                        from dataclasses import replace as _dc_replace
                        return _dc_replace(result, final_text=no_alt_msg)
                    logger.warning(
                        "Failover retry budget exhausted (%d/%d retries attempted).",
                        attempt,
                        effective_max_retries,
                    )
                    _sync_dict_session(result)
                    if hasattr(effective_sink, "on_error"):
                        await effective_sink.on_error(result.final_text or "Agent execution failed.")
                    return result

                attempt += 1
                logger.info(
                    "Initiating failover retry attempt %d/%d for chat %s thread %s",
                    attempt,
                    effective_max_retries,
                    sess.chat_id,
                    sess.thread_id,
                )
                await _safe_sink_status(
                    effective_sink, "🔄 Kuota akun habis, beralih ke akun cadangan..."
                )
                if effective_delay > 0:
                    await asyncio.sleep(effective_delay)
        except asyncio.CancelledError:
            if self._active_proc is not None:
                await self._cleanup_process(self._active_proc)
                self._active_proc = None
            raise


