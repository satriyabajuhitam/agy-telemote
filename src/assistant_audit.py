from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import re
import stat
from typing import Literal, Optional
import unicodedata

from src.identity import ContextIncludeStatus, inspect_assistant_context
from src.workspace import is_assistant_hub, is_reserved_hub_directory

__all__ = [
    "MAX_EXPANDED_AGENTS_BYTES",
    "FORBIDDEN_PARENT_ENTRIES",
    "AuditCheckResult",
    "AssistantAuditReport",
    "is_lightweight_native_assistant",
    "audit_assistant_workspace",
    "format_audit_report",
]

MAX_EXPANDED_AGENTS_BYTES: int = 24_000

FORBIDDEN_PARENT_ENTRIES: tuple[str, ...] = (
    ".git",
    ".agents",
    ".agent",
    "_agents",
    "_agent",
    "AGENTS.md",
    "GEMINI.md",
)

AuditStatus = Literal["pass", "info", "warn", "fail"]

_INCLUDE_PATTERN: re.Pattern[str] = re.compile(r"@\[([^\]]+)\]\(([^)]+)\)")

_GATEWAY_GITIGNORE_PATTERNS: frozenset[str] = frozenset(
    {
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
)

_ENV_GITIGNORE_PATTERNS: frozenset[str] = frozenset(
    {
        ".env",
        "/.env",
        "**/.env",
        ".env*",
        "/.env*",
        "**/.env*",
    }
)


@dataclass(frozen=True)
class AuditCheckResult:
    """Single immutable check result produced by the Lightweight Native audit."""

    name: str
    status: AuditStatus
    detail: str


@dataclass(frozen=True)
class AssistantAuditReport:
    """Immutable aggregate audit report for a Lightweight Native Target Project."""

    target_project: Path
    parent_root: Path
    checks: tuple[AuditCheckResult, ...]
    is_assistant_workspace: bool
    expanded_agents_bytes: Optional[int] = None

    @property
    def has_failures(self) -> bool:
        return any(check.status == "fail" for check in self.checks)

    @property
    def has_warnings(self) -> bool:
        return any(check.status == "warn" for check in self.checks)

    @property
    def ok(self) -> bool:
        return not self.has_failures


def _normalize_candidate_path(target_project: Path | str) -> Optional[Path]:
    """Build a normalized Path from user input without raising on invalid values."""
    if not isinstance(target_project, (Path, str)):
        return None
    raw = unicodedata.normalize("NFC", str(target_project).strip())
    if not raw or "\x00" in raw:
        return None
    try:
        candidate = Path(raw)
        if raw == "~" or raw.startswith("~/"):
            candidate = candidate.expanduser()
        return candidate
    except (OSError, RuntimeError, ValueError):
        return None


def _safe_resolve_path(candidate: Path) -> Path:
    """Resolve symlinks when possible, falling back to the unresolved candidate on OS errors."""
    try:
        return candidate.resolve()
    except (OSError, RuntimeError, ValueError):
        return candidate


def _safe_is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except (OSError, RuntimeError, ValueError):
        return False


def _safe_is_dir(path: Path) -> bool:
    try:
        return path.is_dir()
    except (OSError, RuntimeError, ValueError):
        return False


def is_lightweight_native_assistant(target_project: Path | str) -> bool:
    """Return True if target_project is a Lightweight Native assistant workspace."""
    candidate = _normalize_candidate_path(target_project)
    if candidate is None:
        return False

    resolved = _safe_resolve_path(candidate)

    try:
        if is_reserved_hub_directory(candidate) or is_reserved_hub_directory(resolved):
            return False
    except (OSError, RuntimeError, ValueError):
        return False

    if _safe_is_file(candidate / ".agents" / "rules" / "01-identity.md"):
        return True
    if resolved != candidate and _safe_is_file(resolved / ".agents" / "rules" / "01-identity.md"):
        return True

    try:
        if resolved.parent != resolved and is_assistant_hub(resolved.parent):
            return not is_reserved_hub_directory(resolved)
        if candidate.parent != candidate and is_assistant_hub(candidate.parent):
            return not is_reserved_hub_directory(candidate)
    except (OSError, RuntimeError, ValueError):
        return False

    return False


def _check_git_boundary(target_path: Path) -> AuditCheckResult:
    git_marker = target_path / ".git"
    try:
        if git_marker.is_dir() or git_marker.is_file():
            return AuditCheckResult(
                name="git_boundary",
                status="pass",
                detail=f"Found isolated .git boundary at {git_marker}.",
            )
    except (OSError, RuntimeError) as exc:
        return AuditCheckResult(
            name="git_boundary",
            status="fail",
            detail=f"Cannot inspect .git inside {target_path}: {exc}",
        )
    return AuditCheckResult(
        name="git_boundary",
        status="fail",
        detail=f"Missing .git inside {target_path}; initialize an isolated git repository.",
    )


def _check_clean_parent_root(parent_root: Path, target_path: Path) -> AuditCheckResult:
    if parent_root == target_path:
        return AuditCheckResult(
            name="clean_parent_root",
            status="fail",
            detail=f"Target project {target_path} has no distinct parent hub root.",
        )

    try:
        entry_names = {entry.name for entry in parent_root.iterdir()}
    except (PermissionError, OSError, RuntimeError) as exc:
        return AuditCheckResult(
            name="clean_parent_root",
            status="fail",
            detail=f"Cannot inspect parent hub root {parent_root}: {exc}",
        )

    found: list[str] = []
    for forbidden in FORBIDDEN_PARENT_ENTRIES:
        if forbidden in entry_names:
            found.append(forbidden)
            continue
        probe = parent_root / forbidden
        try:
            if probe.exists() or probe.is_symlink():
                found.append(forbidden)
        except (PermissionError, OSError, RuntimeError) as exc:
            return AuditCheckResult(
                name="clean_parent_root",
                status="fail",
                detail=f"Cannot inspect parent hub root entry {probe}: {exc}",
            )

    if found:
        return AuditCheckResult(
            name="clean_parent_root",
            status="fail",
            detail=f"Parent root {parent_root} contains conflicting entries: {', '.join(found)}.",
        )
    return AuditCheckResult(
        name="clean_parent_root",
        status="pass",
        detail=f"Parent root {parent_root} is free of conflicting workspace entries.",
    )


def _check_no_rules_json(target_path: Path) -> AuditCheckResult:
    rules_json = target_path / ".agents" / "rules.json"
    try:
        if rules_json.exists() or rules_json.is_symlink():
            return AuditCheckResult(
                name="no_rules_json",
                status="fail",
                detail=f"Unsupported legacy {rules_json} present; migrate to .agents/rules/*.md and AGENTS.md includes.",
            )
    except (OSError, RuntimeError) as exc:
        return AuditCheckResult(
            name="no_rules_json",
            status="fail",
            detail=f"Cannot inspect {rules_json}: {exc}",
        )
    return AuditCheckResult(
        name="no_rules_json",
        status="pass",
        detail="No unsupported legacy .agents/rules.json present.",
    )


def _read_agents_md_strict(target_path: Path) -> tuple[Optional[str], Optional[str]]:
    """Read AGENTS.md as strict UTF-8 without replacement; return (text, error_detail)."""
    agents_md = target_path / "AGENTS.md"
    try:
        if not (agents_md.exists() or agents_md.is_symlink()):
            return None, f"Missing {agents_md}."
        if not agents_md.is_file():
            return None, f"{agents_md} is not a regular file."
        content = agents_md.read_text(encoding="utf-8")
        return content, None
    except UnicodeDecodeError as exc:
        return None, f"{agents_md} is not valid UTF-8: {exc}"
    except (PermissionError, OSError, RuntimeError) as exc:
        return None, f"Cannot read {agents_md}: {exc}"


def _is_user_include(inc: ContextIncludeStatus) -> bool:
    if inc.label.strip().lower() == "user":
        return True
    if inc.resolved_path is not None and inc.resolved_path.name.lower() == "user.md":
        return True
    return False


def _describe_include_failure(inc: ContextIncludeStatus) -> str:
    raw = inc.raw_path
    try:
        Path(raw).stat()
    except (OSError, RuntimeError) as exc:
        return f"broken include '{raw}': {exc}"
    return f"broken or missing include '{raw}'"


def _check_agents_and_includes(
    target_path: Path,
    agents_content: Optional[str],
    agents_error: Optional[str],
    includes: tuple[ContextIncludeStatus, ...],
) -> AuditCheckResult:
    if agents_content is None:
        return AuditCheckResult(
            name="agents_md_and_user_include",
            status="fail",
            detail=agents_error or f"Missing or unreadable {target_path / 'AGENTS.md'}.",
        )

    if not includes:
        return AuditCheckResult(
            name="agents_md_and_user_include",
            status="fail",
            detail=f"No @[label](path) includes found in {target_path / 'AGENTS.md'}; add @[User](/abs/path/to/USER.md).",
        )

    problems: list[str] = []
    valid_user_include = False
    verified_targets: list[str] = []

    for inc in includes:
        raw_target = Path(inc.raw_path)
        if not raw_target.is_absolute():
            problems.append(f"non-absolute include '{inc.raw_path}' (must be an absolute path)")
            continue
        if not inc.exists or inc.resolved_path is None:
            problems.append(_describe_include_failure(inc))
            continue
        try:
            included_text = inc.resolved_path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, PermissionError, OSError, RuntimeError) as exc:
            problems.append(f"cannot read include target '{inc.raw_path}': {exc}")
            continue
        if not included_text.strip():
            problems.append(f"empty include target '{inc.raw_path}'")
            continue
        verified_targets.append(str(inc.resolved_path))
        if _is_user_include(inc):
            valid_user_include = True

    if not valid_user_include:
        problems.append("missing valid absolute @[User](/abs/path/to/USER.md) include")

    if problems:
        return AuditCheckResult(
            name="agents_md_and_user_include",
            status="fail",
            detail="; ".join(problems),
        )

    return AuditCheckResult(
        name="agents_md_and_user_include",
        status="pass",
        detail=f"Verified absolute AGENTS.md include(s): {', '.join(verified_targets)}.",
    )


def _parse_frontmatter(
    content: str,
) -> tuple[Optional[dict[str, str]], Optional[str], Optional[str]]:
    """Extract leading YAML frontmatter key-values and body text without external dependencies."""
    cleaned = content.lstrip("\ufeff")
    lines = cleaned.splitlines()
    start_idx = 0
    while start_idx < len(lines) and not lines[start_idx].strip():
        start_idx += 1

    if start_idx >= len(lines) or lines[start_idx].strip() != "---":
        return None, None, "lacks YAML frontmatter"

    closing_idx: Optional[int] = None
    for idx in range(start_idx + 1, len(lines)):
        if lines[idx].strip() == "---":
            closing_idx = idx
            break

    if closing_idx is None:
        return None, None, "has unclosed YAML frontmatter (missing closing '---')"

    kv: dict[str, str] = {}
    for raw_line in lines[start_idx + 1 : closing_idx]:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or ":" not in stripped:
            continue
        key, val = stripped.split(":", 1)
        clean_val = val.split("#", 1)[0].strip().strip("'\"")
        kv[key.strip()] = clean_val

    body = "\n".join(lines[closing_idx + 1 :]).strip()
    return kv, body, None


def _check_identity_and_soul_rules(target_path: Path) -> AuditCheckResult:
    required_files = (
        target_path / ".agents" / "rules" / "01-identity.md",
        target_path / ".agents" / "rules" / "02-soul.md",
    )
    problems: list[str] = []

    for rule_file in required_files:
        try:
            is_file = rule_file.is_file()
        except (PermissionError, OSError, RuntimeError) as exc:
            problems.append(f"cannot access {rule_file.name}: {exc}")
            continue

        if not is_file:
            problems.append(f"missing {rule_file.name}")
            continue

        try:
            content = rule_file.read_text(encoding="utf-8")
        except (UnicodeDecodeError, PermissionError, OSError, RuntimeError) as exc:
            problems.append(f"cannot read {rule_file.name}: {exc}")
            continue

        fm, body, fm_error = _parse_frontmatter(content)
        if fm_error is not None or fm is None or body is None:
            problems.append(f"{rule_file.name} {fm_error or 'invalid frontmatter'}")
            continue

        trigger = fm.get("trigger")
        if trigger == "alwaysOn":
            problems.append(
                f"{rule_file.name} uses camelCase 'alwaysOn' (must be 'trigger: always_on')"
            )
        elif trigger != "always_on":
            problems.append(f"{rule_file.name} missing 'trigger: always_on' in frontmatter")

        if not body:
            problems.append(f"{rule_file.name} has empty rule body after frontmatter")

    if problems:
        return AuditCheckResult(
            name="identity_and_soul_rules",
            status="fail",
            detail="; ".join(problems),
        )
    return AuditCheckResult(
        name="identity_and_soul_rules",
        status="pass",
        detail="01-identity.md and 02-soul.md exist with valid 'trigger: always_on' frontmatter and non-empty bodies.",
    )


def _check_optional_skills_json(target_path: Path) -> AuditCheckResult:
    skills_json = target_path / ".agents" / "skills.json"
    try:
        if not (skills_json.exists() or skills_json.is_symlink()):
            return AuditCheckResult(
                name="optional_skills_json",
                status="pass",
                detail="No .agents/skills.json present (optional).",
            )
        if not skills_json.is_file():
            return AuditCheckResult(
                name="optional_skills_json",
                status="fail",
                detail=f"{skills_json} is not a readable regular file.",
            )
        raw = skills_json.read_text(encoding="utf-8")
        parsed: object = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError, PermissionError, OSError, RuntimeError) as exc:
        return AuditCheckResult(
            name="optional_skills_json",
            status="fail",
            detail=f"Invalid or unreadable {skills_json}: {exc}",
        )

    if not isinstance(parsed, dict):
        return AuditCheckResult(
            name="optional_skills_json",
            status="fail",
            detail=f"{skills_json} must contain a JSON object at top level.",
        )

    return AuditCheckResult(
        name="optional_skills_json",
        status="pass",
        detail=f"Verified valid JSON object in {skills_json}.",
    )


def _check_expanded_agents_budget(
    agents_content: Optional[str],
    agents_error: Optional[str],
) -> tuple[AuditCheckResult, Optional[int]]:
    if agents_content is None:
        return (
            AuditCheckResult(
                name="expanded_agents_budget",
                status="fail",
                detail=f"Cannot compute expanded AGENTS.md size: {agents_error or 'AGENTS.md unreadable.'}",
            ),
            None,
        )

    expansion_errors: list[str] = []

    def _expand_once(match: re.Match[str]) -> str:
        raw_target = match.group(2).strip()
        target = Path(raw_target)
        if not target.is_absolute():
            return match.group(0)
        try:
            resolved = target.resolve(strict=True)
            if not resolved.is_file():
                return match.group(0)
            return resolved.read_text(encoding="utf-8")
        except FileNotFoundError:
            return match.group(0)
        except (UnicodeDecodeError, PermissionError, OSError, RuntimeError) as exc:
            expansion_errors.append(f"'{raw_target}': {exc}")
            return match.group(0)

    # Single-pass regex substitution prevents recursive expansion of nested @[...] tokens.
    expanded_text = _INCLUDE_PATTERN.sub(_expand_once, agents_content)
    expanded_bytes = len(expanded_text.encode("utf-8"))

    if expansion_errors:
        return (
            AuditCheckResult(
                name="expanded_agents_budget",
                status="fail",
                detail=(
                    f"Cannot reliably expand AGENTS.md include(s) ({'; '.join(expansion_errors)}); "
                    f"partial expanded size is {expanded_bytes:,} UTF-8 bytes."
                ),
            ),
            None,
        )

    if expanded_bytes > MAX_EXPANDED_AGENTS_BYTES:
        return (
            AuditCheckResult(
                name="expanded_agents_budget",
                status="fail",
                detail=(
                    f"Expanded AGENTS.md is {expanded_bytes:,} UTF-8 bytes "
                    f"(exceeds {MAX_EXPANDED_AGENTS_BYTES:,}-byte Antigravity limit)."
                ),
            ),
            expanded_bytes,
        )

    return (
        AuditCheckResult(
            name="expanded_agents_budget",
            status="pass",
            detail=(
                f"Expanded AGENTS.md is {expanded_bytes:,} UTF-8 bytes "
                f"(<= {MAX_EXPANDED_AGENTS_BYTES:,}-byte limit)."
            ),
        ),
        expanded_bytes,
    )


def _check_host_env_permissions(host_env_file: Optional[Path]) -> AuditCheckResult:
    if host_env_file is None:
        return AuditCheckResult(
            name="host_env_permissions",
            status="fail",
            detail="No host .env configuration file provided or found.",
        )

    env_path = Path(host_env_file)
    try:
        if not env_path.is_file():
            return AuditCheckResult(
                name="host_env_permissions",
                status="fail",
                detail=f"Host .env file missing: {env_path}",
            )
        mode = stat.S_IMODE(env_path.stat().st_mode)
    except (PermissionError, OSError, RuntimeError) as exc:
        return AuditCheckResult(
            name="host_env_permissions",
            status="fail",
            detail=f"Cannot inspect host .env {env_path}: {exc}",
        )

    if mode != 0o600:
        return AuditCheckResult(
            name="host_env_permissions",
            status="fail",
            detail=f"Host .env {env_path} has mode {oct(mode)} (expected 0o600).",
        )

    return AuditCheckResult(
        name="host_env_permissions",
        status="pass",
        detail=f"Host .env {env_path} exists with secure 0600 permissions.",
    )


def _check_no_local_env(target_path: Path) -> AuditCheckResult:
    local_env = target_path / ".env"
    try:
        if local_env.exists() or local_env.is_symlink():
            return AuditCheckResult(
                name="no_local_env",
                status="fail",
                detail=(
                    f"Local {local_env} exists inside assistant Target Project; "
                    "store secrets exclusively in host .env and remove the local file manually."
                ),
            )
    except (PermissionError, OSError, RuntimeError) as exc:
        return AuditCheckResult(
            name="no_local_env",
            status="fail",
            detail=f"Cannot inspect {local_env}: {exc}",
        )

    return AuditCheckResult(
        name="no_local_env",
        status="pass",
        detail="No local .env secret file inside assistant Target Project.",
    )


def _check_gitignore_hygiene(target_path: Path) -> AuditCheckResult:
    gitignore_path = target_path / ".gitignore"
    try:
        if not (gitignore_path.exists() or gitignore_path.is_symlink()):
            return AuditCheckResult(
                name="gitignore_hygiene",
                status="fail",
                detail=f"Missing {gitignore_path}; add .gateway/ and .env ignore rules.",
            )
        if not gitignore_path.is_file():
            return AuditCheckResult(
                name="gitignore_hygiene",
                status="fail",
                detail=f"{gitignore_path} is not a regular file.",
            )
        content = gitignore_path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, PermissionError, OSError, RuntimeError) as exc:
        return AuditCheckResult(
            name="gitignore_hygiene",
            status="fail",
            detail=f"Cannot read {gitignore_path}: {exc}",
        )

    tokens = {
        line.split("#", 1)[0].strip()
        for line in content.splitlines()
        if line.split("#", 1)[0].strip()
    }
    has_gateway = any(tok in _GATEWAY_GITIGNORE_PATTERNS for tok in tokens)
    has_env = any(tok in _ENV_GITIGNORE_PATTERNS for tok in tokens)

    missing: list[str] = []
    if not has_gateway:
        missing.append(".gateway/")
    if not has_env:
        missing.append(".env")

    if missing:
        return AuditCheckResult(
            name="gitignore_hygiene",
            status="fail",
            detail=f"{gitignore_path} does not cover: {', '.join(missing)}.",
        )

    return AuditCheckResult(
        name="gitignore_hygiene",
        status="pass",
        detail=f"{gitignore_path} covers both .gateway/ and .env.",
    )


def _check_desktop_ide_permission_grants(parent_root: Path) -> Optional[AuditCheckResult]:
    found_shared_dirs: list[str] = []
    shared_knowledge = parent_root / "shared" / "knowledge"
    exchange_dir = parent_root / "exchange"

    if _safe_is_dir(shared_knowledge):
        found_shared_dirs.append(str(shared_knowledge))
    if _safe_is_dir(exchange_dir):
        found_shared_dirs.append(str(exchange_dir))

    if not found_shared_dirs:
        return None

    return AuditCheckResult(
        name="desktop_ide_permission_grants",
        status="info",
        detail=(
            f"Detected shared hub paths ({', '.join(found_shared_dirs)}). "
            "If opening this Target Project in Antigravity Desktop IDE, configure Project Settings "
            "permissionGrants manually (this audit is read-only and never modifies IDE files)."
        ),
    )


def audit_assistant_workspace(
    target_project: Path | str,
    *,
    host_env_file: Optional[Path] = None,
    check_secret_hygiene: bool = False,
) -> AssistantAuditReport:
    """Run read-only Lightweight Native compatibility and optional secret-hygiene checks."""
    candidate = _normalize_candidate_path(target_project)
    if candidate is None:
        fallback = Path(".")
        return AssistantAuditReport(
            target_project=fallback,
            parent_root=fallback.parent,
            checks=(
                AuditCheckResult(
                    name="target_project_path",
                    status="fail",
                    detail=f"Invalid target project path: {target_project!r}",
                ),
            ),
            is_assistant_workspace=False,
            expanded_agents_bytes=None,
        )

    target_path = _safe_resolve_path(candidate)
    parent_root = target_path.parent
    is_assistant = is_lightweight_native_assistant(target_path)

    agents_content, agents_error = _read_agents_md_strict(target_path)
    context_summary = inspect_assistant_context(target_path)

    checks: list[AuditCheckResult] = [
        _check_git_boundary(target_path),
        _check_clean_parent_root(parent_root, target_path),
        _check_no_rules_json(target_path),
        _check_agents_and_includes(
            target_path,
            agents_content,
            agents_error,
            context_summary.includes,
        ),
        _check_identity_and_soul_rules(target_path),
        _check_optional_skills_json(target_path),
    ]

    budget_check, expanded_bytes = _check_expanded_agents_budget(agents_content, agents_error)
    checks.append(budget_check)

    if check_secret_hygiene:
        checks.append(_check_host_env_permissions(host_env_file))
        checks.append(_check_no_local_env(target_path))
        checks.append(_check_gitignore_hygiene(target_path))
        ide_info = _check_desktop_ide_permission_grants(parent_root)
        if ide_info is not None:
            checks.append(ide_info)

    return AssistantAuditReport(
        target_project=target_path,
        parent_root=parent_root,
        checks=tuple(checks),
        is_assistant_workspace=is_assistant,
        expanded_agents_bytes=expanded_bytes,
    )


def format_audit_report(report: AssistantAuditReport, *, strict: bool = False) -> str:
    """Format an AssistantAuditReport with [PASS]/[INFO]/[WARN]/[FAIL] tags."""
    lines: list[str] = [
        f"Assistant Audit: {report.target_project}",
        f"Parent Root: {report.parent_root}",
    ]
    if report.expanded_agents_bytes is not None:
        lines.append(
            f"Expanded AGENTS.md: {report.expanded_agents_bytes:,} / {MAX_EXPANDED_AGENTS_BYTES:,} UTF-8 bytes"
        )

    for check in report.checks:
        if check.status == "pass":
            tag = "[PASS]"
        elif check.status == "info":
            tag = "[INFO]"
        elif check.status == "warn":
            tag = "[WARN]"
        else:
            tag = "[FAIL]" if strict else "[WARN]"
        lines.append(f"{tag} {check.name}: {check.detail}")

    return "\n".join(lines)
