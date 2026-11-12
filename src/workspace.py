from collections.abc import Iterable
from dataclasses import dataclass, field
import logging
from pathlib import Path
import secrets
import threading
import time
from typing import Callable, Optional
import unicodedata

from src import config

logger = logging.getLogger("agy-telemote")

PROTECTED_SYSTEM_ROOTS = frozenset(
    {
        Path("/"),
        Path("/etc"),
        Path("/usr"),
        Path("/bin"),
        Path("/sbin"),
        Path("/lib"),
        Path("/lib64"),
        Path("/sys"),
        Path("/proc"),
        Path("/dev"),
        Path("/boot"),
        Path("/root"),
        Path("/var"),
    }
)


class WorkspaceContainmentError(Exception):
    """Raised when a candidate workspace target violates containment rules."""


@dataclass(frozen=True)
class ResolvedWorkspace:
    path: Path
    matched_root: Path
    is_home_anchor: bool
    exists: bool
    raw_input: str = ""


@dataclass(frozen=True)
class PendingBindRequest:
    token: str
    chat_id: int
    thread_id: int
    user_id: int
    target_path: Path
    created_at: float = field(default_factory=time.monotonic)

    def __post_init__(self) -> None:
        if not isinstance(self.target_path, Path):
            object.__setattr__(self, "target_path", Path(self.target_path))


class PendingBindTracker:
    """In-memory ephemeral tracker for missing-directory Confirmation Gates with 5-minute TTL."""

    DEFAULT_TTL: float = 300.0  # 5 minutes / 300 seconds

    _default: Optional["PendingBindTracker"] = None
    _default_lock: threading.Lock = threading.Lock()

    def __init__(
        self,
        ttl: float = 300.0,
        clock_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.ttl = ttl
        self.clock_fn = clock_fn
        self._requests: dict[str, PendingBindRequest] = {}
        self._consumed_tokens: dict[str, float] = {}
        self._lock = threading.RLock()
        self.register = self.register_request  # type: ignore[assignment]
        self.get = self.get_request  # type: ignore[assignment]
        self.consume = self.consume_request  # type: ignore[assignment]
        self.remove = self.remove_request  # type: ignore[assignment]
        self.clear = self.clear_requests  # type: ignore[assignment]
        self.get_pending = self.get_pending_request  # type: ignore[assignment]
        self.is_consumed = self.is_consumed_token  # type: ignore[assignment]
        self.prune_expired = self.prune_expired_requests  # type: ignore[assignment]

    @classmethod
    def get_default(cls) -> "PendingBindTracker":
        with cls._default_lock:
            if cls._default is None:
                cls._default = cls()
            return cls._default

    @classmethod
    def reset_default(cls) -> None:
        with cls._default_lock:
            cls._default = None

    @classmethod
    def set_default(cls, tracker: Optional["PendingBindTracker"]) -> None:
        with cls._default_lock:
            cls._default = tracker

    def register_request(
        self,
        chat_id: int,
        thread_id: int,
        user_id: int,
        target_path: Path | str,
        token: Optional[str] = None,
    ) -> PendingBindRequest:
        with self._lock:
            self._prune_expired_locked()
            tok = token or secrets.token_hex(16)
            path_obj = Path(target_path).resolve() if not isinstance(target_path, Path) else target_path
            req = PendingBindRequest(
                token=tok,
                chat_id=chat_id,
                thread_id=thread_id,
                user_id=user_id,
                target_path=path_obj,
                created_at=self.clock_fn(),
            )
            self._requests[tok] = req
            return req

    def get_request(self, token: str) -> Optional[PendingBindRequest]:
        with self._lock:
            req = self._requests.get(token)
            if not req:
                return None
            if (self.clock_fn() - req.created_at) > self.ttl:
                del self._requests[token]
                return None
            return req

    def consume_request(self, token: str) -> Optional[PendingBindRequest]:
        with self._lock:
            req = self._requests.pop(token, None)
            if not req:
                return None
            if (self.clock_fn() - req.created_at) > self.ttl:
                return None
            self._consumed_tokens[token] = self.clock_fn()
            return req

    def is_consumed_token(self, token: str) -> bool:
        with self._lock:
            ts = self._consumed_tokens.get(token)
            if ts is None:
                return False
            if (self.clock_fn() - ts) > self.ttl:
                del self._consumed_tokens[token]
                return False
            return True

    def remove_request(self, token: str) -> Optional[PendingBindRequest]:
        with self._lock:
            return self._requests.pop(token, None)

    def clear_requests(self) -> None:
        with self._lock:
            self._requests.clear()
            self._consumed_tokens.clear()

    def get_pending_request(self, chat_id: int, thread_id: int) -> Optional[PendingBindRequest]:
        with self._lock:
            now = self.clock_fn()
            for tok, req in list(self._requests.items()):
                if req.chat_id == chat_id and req.thread_id == thread_id:
                    if (now - req.created_at) > self.ttl:
                        del self._requests[tok]
                        return None
                    return req
            return None

    def prune_expired_requests(self) -> int:
        with self._lock:
            return self._prune_expired_locked()

    def _prune_expired_locked(self) -> int:
        now = self.clock_fn()
        expired = [t for t, r in self._requests.items() if (now - r.created_at) > self.ttl]
        for t in expired:
            del self._requests[t]
        expired_consumed = [t for t, ts in self._consumed_tokens.items() if (now - ts) > self.ttl]
        for t in expired_consumed:
            del self._consumed_tokens[t]
        return len(expired)

    @classmethod
    def register(
        cls,
        chat_id: int,
        thread_id: int,
        user_id: int,
        target_path: Path | str,
        token: Optional[str] = None,
    ) -> PendingBindRequest:
        return cls.get_default().register_request(
            chat_id=chat_id,
            thread_id=thread_id,
            user_id=user_id,
            target_path=target_path,
            token=token,
        )

    @classmethod
    def get(cls, token: str) -> Optional[PendingBindRequest]:
        return cls.get_default().get_request(token)

    @classmethod
    def consume(cls, token: str) -> Optional[PendingBindRequest]:
        return cls.get_default().consume_request(token)

    @classmethod
    def is_consumed(cls, token: str) -> bool:
        return cls.get_default().is_consumed_token(token)

    @classmethod
    def remove(cls, token: str) -> Optional[PendingBindRequest]:
        return cls.get_default().remove_request(token)

    @classmethod
    def clear(cls) -> None:
        cls.get_default().clear_requests()

    @classmethod
    def prune_expired(cls) -> int:
        return cls.get_default().prune_expired_requests()

    @classmethod
    def get_pending(cls, chat_id: int, thread_id: int) -> Optional[PendingBindRequest]:
        return cls.get_default().get_pending_request(chat_id, thread_id)


def _normalize_root(p: Path | str) -> Path:
    p_path = Path(p)
    raw = unicodedata.normalize("NFC", str(p_path).strip())
    if raw == "~" or raw.startswith("~/"):
        user_home = Path(getattr(config, "USER_HOME_DIR", Path.home())).resolve()
        if raw == "~":
            return user_home
        return (user_home / raw[2:]).resolve()
    elif raw.startswith("~"):
        return Path(raw).expanduser().resolve()
    return Path(raw).resolve()


def _resolve_unicode_candidate(base: Path, relative_str: str) -> Path:
    direct = base / relative_str
    if direct.exists():
        return direct
    nfd_direct = base / unicodedata.normalize("NFD", relative_str)
    if nfd_direct.exists():
        return nfd_direct
    curr = base
    parts = [p for p in relative_str.replace("\\", "/").split("/") if p and p != "."]
    matched = True
    for part in parts:
        step_nfc = curr / unicodedata.normalize("NFC", part)
        step_nfd = curr / unicodedata.normalize("NFD", part)
        if step_nfc.exists():
            curr = step_nfc
        elif step_nfd.exists():
            curr = step_nfd
        else:
            matched = False
            curr = step_nfc
    if matched and curr.exists():
        return curr
    return direct


def _is_protected_system_path(resolved: Path, allowed_roots: list[Path]) -> bool:
    for allowed in allowed_roots:
        if resolved.is_relative_to(allowed):
            return False
    for protected in PROTECTED_SYSTEM_ROOTS:
        if resolved == protected or (protected != Path("/") and resolved.is_relative_to(protected)):
            return True
    return False


def get_allowed_containment_roots(
    workspace_root: Optional[Path | str] = None,
    allowed_roots: Optional[Iterable[Path | str]] = None,
    project_dir: Optional[Path | str] = None,
) -> tuple[Path, ...]:
    """Return all canonical containment roots permitted for workspace binding."""
    ws_root_cfg = (
        workspace_root if workspace_root is not None else getattr(config, "WORKSPACE_ROOT", None)
    )
    raw_allowed = (
        allowed_roots
        if allowed_roots is not None
        else getattr(config, "ALLOWED_WORKSPACE_ROOTS", ())
    )
    home_anchor_cfg = (
        project_dir if project_dir is not None else getattr(config, "PROJECT_DIR", None)
    )

    roots: list[Path] = []
    if ws_root_cfg is not None:
        roots.append(_normalize_root(ws_root_cfg))
    else:
        user_home = _normalize_root(getattr(config, "USER_HOME_DIR", Path.home()))
        roots.append((user_home / "agy-workspaces").resolve())
    for r in raw_allowed:
        nr = _normalize_root(r)
        if nr not in roots:
            roots.append(nr)
    if home_anchor_cfg is not None:
        nh = _normalize_root(home_anchor_cfg)
        if nh not in roots:
            roots.append(nh)
    return tuple(roots)


def resolve_workspace_target(
    target: Path | str,
    workspace_root: Optional[Path | str] = None,
    allowed_roots: Optional[Iterable[Path | str]] = None,
    project_dir: Optional[Path | str] = None,
) -> ResolvedWorkspace:
    """
    Resolve and validate candidate workspace path against containment rules.

    Relative shorthand names resolve beneath WORKSPACE_ROOT; tilde paths
    expand against USER_HOME_DIR; and absolute paths validate against
    ALLOWED_WORKSPACE_ROOTS or Home Anchor PROJECT_DIR.
    """
    raw_input = unicodedata.normalize("NFC", str(target).strip())
    if target is None or not raw_input:
        raise WorkspaceContainmentError("Workspace path cannot be empty")

    if "\x00" in raw_input:
        raise WorkspaceContainmentError("Workspace path contains null bytes")

    if any(ord(c) < 32 for c in raw_input):
        raise WorkspaceContainmentError("Workspace path contains control characters")

    normalized_separators = raw_input.replace("\\", "/")
    parts = normalized_separators.split("/")
    if any(part == ".." for part in parts):
        raise WorkspaceContainmentError("Path traversal segments ('..') are not allowed")

    clean_parts = [p for p in parts if p]
    if raw_input == "." or (clean_parts and set(clean_parts) == {"."}):
        raise WorkspaceContainmentError("Bare dot shorthand is not allowed")

    if (
        raw_input == "~"
        or raw_input == "~/"
        or (
            raw_input.startswith("~/")
            and (not raw_input[2:].strip("/") or set(raw_input[2:].strip("/").split("/")) == {"."})
        )
    ):
        raise WorkspaceContainmentError("Bare user home '~' is not an allowed workspace")

    if raw_input.startswith("~") and not raw_input.startswith("~/"):
        raise WorkspaceContainmentError(f"Foreign user tildes are not allowed: {raw_input!r}")

    user_home = _normalize_root(getattr(config, "USER_HOME_DIR", Path.home()))
    ws_root_cfg = (
        workspace_root if workspace_root is not None else getattr(config, "WORKSPACE_ROOT", None)
    )
    if ws_root_cfg is None:
        ws_root = (user_home / "agy-workspaces").resolve()
    else:
        ws_root = _normalize_root(ws_root_cfg)

    if raw_input.startswith("~/"):
        candidate = _resolve_unicode_candidate(user_home, raw_input[2:])
    elif Path(raw_input).is_absolute():
        candidate = _resolve_unicode_candidate(Path("/"), raw_input.lstrip("/"))
    else:
        candidate = _resolve_unicode_candidate(ws_root, raw_input)

    try:
        resolved_path = candidate.resolve()
    except (RuntimeError, OSError) as exc:
        raise WorkspaceContainmentError(
            f"Cannot resolve workspace path '{candidate}': {exc}"
        ) from exc

    for p in (candidate, *candidate.parents):
        if p.is_symlink() and not p.exists():
            raise WorkspaceContainmentError(
                f"Target path '{candidate}' contains broken symbolic link: '{p}'"
            )
        if p != candidate and p.exists() and not p.is_dir():
            raise WorkspaceContainmentError(
                f"Parent path segment '{p}' in '{candidate}' is not a directory"
            )

    if candidate.exists() and not candidate.is_dir():
        raise WorkspaceContainmentError(f"Target path '{candidate}' is not a directory")

    for p in (resolved_path, *resolved_path.parents):
        if p.is_symlink() and not p.exists():
            raise WorkspaceContainmentError(
                f"Resolved path '{resolved_path}' contains broken symbolic link: '{p}'"
            )
        if p != resolved_path and p.exists() and not p.is_dir():
            raise WorkspaceContainmentError(
                f"Parent path segment '{p}' in '{resolved_path}' is not a directory"
            )

    if resolved_path.exists() and not resolved_path.is_dir():
        raise WorkspaceContainmentError(
            f"Target path '{candidate}' (resolved: '{resolved_path}') is not a directory"
        )

    home_anchor_cfg = (
        project_dir if project_dir is not None else getattr(config, "PROJECT_DIR", None)
    )
    home_anchor = _normalize_root(home_anchor_cfg) if home_anchor_cfg is not None else None
    raw_allowed = (
        allowed_roots
        if allowed_roots is not None
        else getattr(config, "ALLOWED_WORKSPACE_ROOTS", ())
    )
    allowed_list = [_normalize_root(r) for r in raw_allowed]

    if resolved_path == user_home:
        raise WorkspaceContainmentError(
            f"Target path '{resolved_path}' is user home directory, which is not an allowed workspace"
        )

    exempt_roots = [r for r in [ws_root, *allowed_list] if r not in PROTECTED_SYSTEM_ROOTS]
    if _is_protected_system_path(resolved_path, exempt_roots):
        raise WorkspaceContainmentError(f"Target path '{resolved_path}' is a protected system path")

    if resolved_path == ws_root:
        raise WorkspaceContainmentError(
            f"Bare WORKSPACE_ROOT '{ws_root}' is not an allowed workspace target; target must be a subdirectory"
        )

    matched_root: Optional[Path] = None
    is_home_anchor: bool = False

    if home_anchor is not None and resolved_path == home_anchor:
        matched_root = home_anchor
        is_home_anchor = True
    elif resolved_path.is_relative_to(ws_root):
        matched_root = ws_root
        is_home_anchor = home_anchor is not None and resolved_path == home_anchor
    else:
        for ar in allowed_list:
            if resolved_path.is_relative_to(ar):
                matched_root = ar
                is_home_anchor = home_anchor is not None and resolved_path == home_anchor
                break

    if (
        matched_root is None
        and home_anchor is not None
        and resolved_path.is_relative_to(home_anchor)
    ):
        matched_root = home_anchor
        is_home_anchor = resolved_path == home_anchor

    if matched_root is None:
        raise WorkspaceContainmentError(
            f"Target path '{candidate}' (resolved: '{resolved_path}') is outside allowed workspace containment roots "
            f"(WORKSPACE_ROOT: {ws_root}, ALLOWED_WORKSPACE_ROOTS: {allowed_list}, PROJECT_DIR: {home_anchor})"
        )

    exists = resolved_path.is_dir()

    return ResolvedWorkspace(
        path=resolved_path,
        matched_root=matched_root,
        is_home_anchor=is_home_anchor,
        exists=exists,
        raw_input=str(target),
    )


def is_workspace_contained(
    target: Path | str,
    workspace_root: Optional[Path | str] = None,
    allowed_roots: Optional[Iterable[Path | str]] = None,
    project_dir: Optional[Path | str] = None,
) -> bool:
    """Return True if target resolves within allowed containment roots."""
    try:
        resolve_workspace_target(
            target=target,
            workspace_root=workspace_root,
            allowed_roots=allowed_roots,
            project_dir=project_dir,
        )
        return True
    except (WorkspaceContainmentError, ValueError):
        return False


def ensure_project_gateway_gitignore(target_project: Path | str) -> None:
    """Ensure .gateway/ is listed in target_project's .gitignore idempotently.

    Preserves existing rules and trailing newlines, creating .gitignore if missing.
    Logs warning on PermissionError / OSError without raising.
    """
    proj_path = Path(target_project).resolve()
    gitignore_path = proj_path / ".gitignore"
    try:
        if not gitignore_path.exists():
            gitignore_path.write_text(".gateway/\n", encoding="utf-8")
            return

        content = gitignore_path.read_text(encoding="utf-8")
        lines = [line.strip() for line in content.splitlines()]

        ignored_patterns = {
            ".gateway",
            ".gateway/",
            "/.gateway",
            "/.gateway/",
            "**/.gateway",
            "**/.gateway/",
            ".gateway/*",
            "/.gateway/*",
            "**/.gateway/*",
        }
        if any(
            line in ignored_patterns or line.split("#", 1)[0].strip() in ignored_patterns
            for line in lines
        ):
            return

        if not content:
            new_content = ".gateway/\n"
        elif content.endswith("\n"):
            new_content = content + ".gateway/\n"
        else:
            new_content = content + "\n.gateway/\n"

        gitignore_path.write_text(new_content, encoding="utf-8")
    except (PermissionError, OSError) as exc:
        logger.warning(
            "Failed to ensure .gateway/ in .gitignore for target project %s: %s",
            proj_path,
            exc,
        )

