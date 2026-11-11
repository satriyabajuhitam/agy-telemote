from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from src import config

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


def _normalize_root(p: Path | str) -> Path:
    p_path = Path(p)
    raw = str(p_path)
    if raw == "~" or raw.startswith("~/"):
        user_home = Path(getattr(config, "USER_HOME_DIR", Path.home())).resolve()
        if raw == "~":
            return user_home
        return (user_home / raw[2:]).resolve()
    elif raw.startswith("~"):
        return p_path.expanduser().resolve()
    return p_path.resolve()


def _is_protected_system_path(resolved: Path, allowed_roots: list[Path]) -> bool:
    for allowed in allowed_roots:
        if resolved.is_relative_to(allowed):
            return False
    for protected in PROTECTED_SYSTEM_ROOTS:
        if resolved == protected or (protected != Path("/") and resolved.is_relative_to(protected)):
            return True
    return False


def get_allowed_containment_roots(
    workspace_root: Optional[Path] = None,
    allowed_roots: Optional[Iterable[Path | str]] = None,
    project_dir: Optional[Path] = None,
) -> tuple[Path, ...]:
    """Return all canonical containment roots permitted for workspace binding."""
    ws_root_cfg = workspace_root if workspace_root is not None else getattr(config, "WORKSPACE_ROOT", None)
    raw_allowed = allowed_roots if allowed_roots is not None else getattr(config, "ALLOWED_WORKSPACE_ROOTS", ())
    home_anchor_cfg = project_dir if project_dir is not None else getattr(config, "PROJECT_DIR", None)

    roots: list[Path] = []
    if ws_root_cfg is not None:
        roots.append(_normalize_root(ws_root_cfg))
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
    workspace_root: Optional[Path] = None,
    allowed_roots: Optional[Iterable[Path | str]] = None,
    project_dir: Optional[Path] = None,
) -> ResolvedWorkspace:
    """
    Resolve and validate candidate workspace path against containment rules.

    Relative shorthand names resolve beneath WORKSPACE_ROOT; tilde paths
    expand against USER_HOME_DIR; and absolute paths validate against
    ALLOWED_WORKSPACE_ROOTS or Home Anchor PROJECT_DIR.
    """
    raw_input = str(target).strip()
    if not raw_input:
        raise WorkspaceContainmentError("Workspace path cannot be empty")

    if "\x00" in raw_input:
        raise WorkspaceContainmentError("Workspace path contains null bytes")

    if any(ord(c) < 32 for c in raw_input):
        raise WorkspaceContainmentError("Workspace path contains control characters")

    normalized_separators = raw_input.replace("\\", "/")
    parts = normalized_separators.split("/")
    if any(part == ".." for part in parts):
        raise WorkspaceContainmentError("Path traversal segments ('..') are not allowed")

    if raw_input == "." or set(parts) == {"."}:
        raise WorkspaceContainmentError("Bare dot shorthand is not allowed")

    user_home = _normalize_root(getattr(config, "USER_HOME_DIR", Path.home()))
    ws_root_cfg = workspace_root if workspace_root is not None else getattr(config, "WORKSPACE_ROOT", None)
    if ws_root_cfg is None:
        ws_root_cfg = user_home / "agy-workspaces"

    if raw_input.startswith("~"):
        if raw_input == "~":
            raise WorkspaceContainmentError("Bare user home '~' is not an allowed workspace")
        if not raw_input.startswith("~/"):
            raise WorkspaceContainmentError(f"Foreign user tildes are not allowed: {raw_input!r}")
        candidate = user_home / raw_input[2:]
    elif Path(raw_input).is_absolute():
        candidate = Path(raw_input)
    else:
        candidate = ws_root_cfg / raw_input

    resolved_path = candidate.resolve()
    ws_root = _normalize_root(ws_root_cfg)
    home_anchor_cfg = project_dir if project_dir is not None else getattr(config, "PROJECT_DIR", None)
    home_anchor = _normalize_root(home_anchor_cfg) if home_anchor_cfg is not None else None
    raw_allowed = allowed_roots if allowed_roots is not None else getattr(config, "ALLOWED_WORKSPACE_ROOTS", ())
    allowed_list = [_normalize_root(r) for r in raw_allowed]

    if resolved_path == user_home:
        raise WorkspaceContainmentError(
            f"Target path '{resolved_path}' is user home directory, which is not an allowed workspace"
        )

    if _is_protected_system_path(resolved_path, allowed_list):
        raise WorkspaceContainmentError(f"Target path '{resolved_path}' is a protected system path")

    matched_root: Optional[Path] = None
    is_home_anchor: bool = False

    if home_anchor is not None and resolved_path == home_anchor:
        matched_root = home_anchor
        is_home_anchor = True
    elif resolved_path.is_relative_to(ws_root):
        if resolved_path == ws_root:
            raise WorkspaceContainmentError(
                f"Bare WORKSPACE_ROOT '{ws_root}' is not an allowed workspace target; target must be a subdirectory"
            )
        matched_root = ws_root
        is_home_anchor = home_anchor is not None and resolved_path == home_anchor
    else:
        for ar in allowed_list:
            if resolved_path.is_relative_to(ar):
                matched_root = ar
                is_home_anchor = home_anchor is not None and resolved_path == home_anchor
                break

    if matched_root is None and home_anchor is not None and resolved_path.is_relative_to(home_anchor):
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
    workspace_root: Optional[Path] = None,
    allowed_roots: Optional[Iterable[Path | str]] = None,
    project_dir: Optional[Path] = None,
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
