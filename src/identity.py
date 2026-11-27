from dataclasses import dataclass
import json
from pathlib import Path
import re
from typing import Literal, Optional

__all__ = [
    "AgentProfile",
    "ContextIncludeStatus",
    "AssistantContextSummary",
    "parse_agent_profile",
    "inspect_assistant_context",
]


@dataclass(frozen=True)
class AgentProfile:
    name: str
    archetype: Optional[str]
    source: Literal["identity_rule", "soul", "agents_md", "directory"]
    description: Optional[str] = None
    vibe: Optional[str] = None
    emoji: Optional[str] = None
    core_domain: Optional[str] = None


@dataclass(frozen=True)
class ContextIncludeStatus:
    label: str
    raw_path: str
    resolved_path: Optional[Path]
    exists: bool


@dataclass(frozen=True)
class AssistantContextSummary:
    includes: tuple[ContextIncludeStatus, ...]
    broken_includes: tuple[ContextIncludeStatus, ...]
    has_identity_rule: bool
    has_soul_rule: bool
    has_handoff_rule: bool
    has_skills_manifest: bool
    skills_manifest_valid: Optional[bool]
    has_user_include: bool
    has_business_include: bool


@dataclass(frozen=True)
class _ParsedIdentity:
    name: Optional[str] = None
    archetype: Optional[str] = None
    description: Optional[str] = None
    vibe: Optional[str] = None
    emoji: Optional[str] = None
    core_domain: Optional[str] = None


def _format_directory_name(project_path: Path) -> str:
    """Derives a clean title-cased name from a directory path basename."""
    name = project_path.name
    if not name or name in (".", "/", "\\"):
        try:
            resolved = project_path.resolve()
            name = resolved.name
        except Exception:
            name = ""
    if not name or name in (".", "/", "\\"):
        return "Agent"
    clean = re.sub(r"[-_]+", " ", name).strip()
    return clean.title() if clean else "Agent"


def _parse_frontmatter_identity(content: str) -> Optional[_ParsedIdentity]:
    """Extracts _ParsedIdentity from YAML frontmatter if present."""
    if not content.startswith("---"):
        return None
    parts = content.split("---", 2)
    if len(parts) < 3:
        return None
    frontmatter_text = parts[1]
    name: Optional[str] = None
    archetype: Optional[str] = None
    description: Optional[str] = None

    for line in frontmatter_text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if ":" in line:
            key, val = line.split(":", 1)
            key = key.strip().lower()
            val = val.strip().strip("'\"")
            if key in ("name", "persona", "title"):
                name = val
            elif key == "archetype":
                archetype = val
            elif key == "description":
                description = val

    if name or archetype or description:
        return _ParsedIdentity(name=name, archetype=archetype, description=description)
    return None


_KV_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^[-*]?\s*\*\*([A-Za-z][A-Za-z0-9 _-]*?):\*\*\s*(.*)$"),
    re.compile(r"^[-*]?\s*\*\*([A-Za-z][A-Za-z0-9 _-]*?)\*\*\s*:\s*(.*)$"),
    re.compile(r"^[-*]?\s*([A-Za-z][A-Za-z0-9 _-]*?)\s*:\s*(.*)$"),
)


def _match_kv_line(line: str) -> Optional[tuple[str, str]]:
    """Extracts (key_lower, raw_value) from markdown bullet/plain key-value lines."""
    stripped = line.strip()
    if not stripped or stripped.startswith("<!--"):
        return None
    for pattern in _KV_PATTERNS:
        match = pattern.match(stripped)
        if match:
            return match.group(1).strip().lower(), match.group(2).strip()
    return None


def split_yaml_frontmatter(content: str) -> tuple[Optional[list[str]], Optional[str]]:
    """Split optional leading YAML frontmatter lines from body.

    Returns:
        (None, None) if opening '---' is unclosed,
        (None, cleaned_content) if no leading '---' is present,
        (frontmatter_lines, body_text) when valid closed frontmatter is found.
    """
    cleaned = content.lstrip("\ufeff")
    lines = cleaned.splitlines()
    start_idx = 0
    while start_idx < len(lines) and not lines[start_idx].strip():
        start_idx += 1
    if start_idx < len(lines) and lines[start_idx].strip() == "---":
        closing_idx: Optional[int] = None
        for idx in range(start_idx + 1, len(lines)):
            if lines[idx].strip() == "---":
                closing_idx = idx
                break
        if closing_idx is None:
            return None, None
        return lines[start_idx + 1 : closing_idx], "\n".join(lines[closing_idx + 1 :])
    return None, cleaned


def _strip_yaml_frontmatter_body(content: str) -> Optional[str]:
    """Strips leading YAML frontmatter; returns None if frontmatter is unclosed."""
    _, body = split_yaml_frontmatter(content)
    return body


def _parse_identity_rule(content: str) -> Optional[_ParsedIdentity]:
    """Parses Lightweight Native .agents/rules/01-identity.md markdown content."""
    body = _strip_yaml_frontmatter_body(content)
    if body is None:
        return None

    name: Optional[str] = None
    archetype: Optional[str] = None
    core_domain: Optional[str] = None
    vibe: Optional[str] = None
    emoji: Optional[str] = None
    description: Optional[str] = None

    for line in body.splitlines():
        kv = _match_kv_line(line)
        if not kv:
            continue
        k, raw_val = kv
        val = raw_val.strip().strip("'\"")
        if not val:
            continue
        dot_trimmed = val.rstrip(".").strip()
        if k == "name" and not name and dot_trimmed:
            name = dot_trimmed
        elif k in ("role", "archetype") and not archetype and dot_trimmed:
            archetype = dot_trimmed
        elif k in ("core domain", "core_domain", "core-domain") and not core_domain and dot_trimmed:
            core_domain = dot_trimmed
        elif k == "vibe" and not vibe:
            vibe = val
        elif k == "emoji" and not emoji:
            emoji = val
        elif k == "description" and not description:
            description = raw_val

    if not name:
        return None

    return _ParsedIdentity(
        name=name,
        archetype=archetype,
        description=description,
        vibe=vibe,
        emoji=emoji,
        core_domain=core_domain,
    )


def _parse_bullet_identity(lines: list[str]) -> _ParsedIdentity:
    """Extracts name, archetype, and description from bullet key-value lines."""
    name: Optional[str] = None
    archetype: Optional[str] = None
    description: Optional[str] = None

    for line in lines:
        kv = _match_kv_line(line)
        if not kv:
            continue
        k, raw_val = kv
        v = raw_val.strip().strip("'\"").rstrip(".")
        if not v:
            continue
        if k in ("name", "identity", "persona", "title") and not name:
            name = v
        elif k == "archetype" and not archetype:
            archetype = v
        elif k == "description" and not description:
            description = raw_val

    return _ParsedIdentity(name=name, archetype=archetype, description=description)


def _parse_delimiter_pattern(line: str) -> Optional[_ParsedIdentity]:
    """Parses name, archetype, and description from a single line using delimiter patterns A, B, C, D."""
    cleaned_line = re.sub(r"^[-*]\s+|\d+\.\s+", "", line).strip()
    if not cleaned_line:
        return None

    # Pattern A: Name - Archetype / Name | Archetype / Name – Archetype / Name — Archetype
    delim_match = re.split(r"\s+[-–—|]\s+", cleaned_line, maxsplit=1)
    if len(delim_match) == 2:
        return _ParsedIdentity(
            name=delim_match[0].strip(),
            archetype=delim_match[1].strip().rstrip("."),
        )

    # Pattern B: Name (Archetype)
    paren_match = re.match(r"^(.+?)\s*\((.+?)\)\s*$", cleaned_line)
    if paren_match:
        return _ParsedIdentity(
            name=paren_match.group(1).strip(),
            archetype=paren_match.group(2).strip(),
        )

    # Pattern C: Name: Archetype
    if ":" in cleaned_line:
        parts = cleaned_line.split(":", 1)
        prefix = parts[0].strip().lower()
        if prefix not in ("note", "warning", "tip", "important"):
            return _ParsedIdentity(
                name=parts[0].strip(),
                archetype=parts[1].strip().rstrip("."),
            )

    # Pattern D: Sentence separation (e.g. "Systems Architect & Engine Specialist. A disciplined...")
    if ". " in cleaned_line:
        sentences = cleaned_line.split(". ", 1)
        return _ParsedIdentity(
            name=sentences[0].strip().rstrip("."),
            description=sentences[1].strip(),
        )

    return _ParsedIdentity(name=cleaned_line.rstrip("."))


def _extract_identity_section_text(content: str) -> str:
    """Extracts text under identity headings or falls back to content."""
    heading_pattern = re.compile(
        r"^#{1,6}\s+(?:Identity\s*&\s*Archetype|Identity|Archetype|Persona)\b.*$",
        re.IGNORECASE | re.MULTILINE,
    )
    match = heading_pattern.search(content)
    if match:
        start_idx = match.end()
        next_heading = re.search(r"^#{1,6}\s+", content[start_idx:], re.MULTILINE)
        if next_heading:
            return content[start_idx : start_idx + next_heading.start()]
        return content[start_idx:]

    # Fallback to top-level heading if not # Soul
    lines = content.splitlines()
    for idx, line in enumerate(lines):
        line_str = line.strip()
        if line_str.startswith("#"):
            h_text = line_str.lstrip("#").strip()
            if h_text.lower() != "soul":
                return "\n".join(lines[idx:])

    # Fallback: check entire content excluding # Soul
    cleaned_lines = [
        line_item
        for line_item in content.splitlines()
        if not re.match(r"^#\s+Soul\b", line_item.strip(), re.I)
    ]
    return "\n".join(cleaned_lines)


def _parse_section_identity(content: str) -> Optional[_ParsedIdentity]:
    """Parses identity information from the identity section of markdown content."""
    section_text = _extract_identity_section_text(content)
    lines = [
        line.strip()
        for line in section_text.splitlines()
        if line.strip() and not line.strip().startswith("<!--")
    ]
    if not lines:
        return None

    # Try bullet key-value format first (- **Name**: ..., - **Archetype**: ...)
    bullet_id = _parse_bullet_identity(lines)
    if bullet_id.name:
        return bullet_id

    # Fallback to delimiter pattern on first non-empty line
    first_line = lines[0]
    delim_id = _parse_delimiter_pattern(first_line)
    if not delim_id:
        return bullet_id if (bullet_id.archetype or bullet_id.description) else None

    name = delim_id.name
    archetype = delim_id.archetype or bullet_id.archetype
    description = delim_id.description or bullet_id.description

    # If subsequent line exists and metadata fields are missing, inspect second line
    if len(lines) > 1:
        second_line = lines[1].strip()
        if not archetype and not description:
            if "archetype" in second_line.lower():
                archetype = re.sub(r"^Archetype\s*:\s*", "", second_line, flags=re.I).strip().rstrip(".")
            else:
                description = second_line
        elif not description:
            description = second_line

    return _ParsedIdentity(name=name, archetype=archetype, description=description)


def _parse_soul_markdown(content: str) -> _ParsedIdentity:
    """Parses soul markdown content extracting name, archetype, and description."""
    fm = _parse_frontmatter_identity(content)
    if fm and fm.name:
        return fm

    body = _strip_yaml_frontmatter_body(content)
    if body is None:
        return _ParsedIdentity()

    section_id = _parse_section_identity(body)
    if section_id:
        return section_id

    return _ParsedIdentity()


def _parse_agents_md(content: str) -> Optional[_ParsedIdentity]:
    """Extracts primary H1 title and introductory line from AGENTS.md."""
    lines = content.splitlines()
    h1_title: Optional[str] = None
    intro_line: Optional[str] = None
    found_h1 = False

    for line in lines:
        stripped = line.strip()
        if not stripped or stripped.startswith("<!--"):
            continue
        if stripped.startswith("# ") and not found_h1:
            h1_title = stripped.lstrip("# ").strip()
            found_h1 = True
            continue
        if found_h1:
            if stripped.startswith("#"):
                break
            intro_line = stripped
            break

    if h1_title or intro_line:
        return _ParsedIdentity(name=h1_title, archetype=None, description=intro_line)
    return None


def parse_agent_profile(target_project: Path | str) -> AgentProfile:
    """
    Passively parses the agent's identity from the Target Project.
    Inspection order:
    1. <target_project>/.agents/rules/01-identity.md
       - Strips YAML frontmatter (e.g. trigger: always_on) and extracts
         Name, Role -> archetype, Core Domain, Vibe, and Emoji
    2. <target_project>/.agents/identity/SOUL.md
       - Parses '# Identity & Archetype' or frontmatter
       - Extracts Agent Profile title and archetype description
    3. <target_project>/AGENTS.md
       - Parses primary H1 heading and introductory line
    4. Target project directory name fallback (e.g. 'content-creator' -> 'Content Creator')

    Returns AgentProfile with resolved metadata. Never raises exceptions.
    """
    try:
        project_path = Path(target_project)
    except Exception:
        return AgentProfile(name="Agent", archetype=None, source="directory")

    # Priority 1: .agents/rules/01-identity.md
    try:
        identity_rule_file = project_path / ".agents" / "rules" / "01-identity.md"
        if identity_rule_file.is_file():
            content = identity_rule_file.read_text(encoding="utf-8", errors="replace").strip()
            if content:
                identity = _parse_identity_rule(content)
                if identity and identity.name:
                    return AgentProfile(
                        name=identity.name,
                        archetype=identity.archetype,
                        source="identity_rule",
                        description=identity.description,
                        vibe=identity.vibe,
                        emoji=identity.emoji,
                        core_domain=identity.core_domain,
                    )
    except Exception:
        pass

    # Priority 2: .agents/identity/SOUL.md
    try:
        soul_file = project_path / ".agents" / "identity" / "SOUL.md"
        if soul_file.is_file():
            content = soul_file.read_text(encoding="utf-8", errors="replace").strip()
            if content:
                identity = _parse_soul_markdown(content)
                if identity.name:
                    return AgentProfile(
                        name=identity.name,
                        archetype=identity.archetype,
                        source="soul",
                        description=identity.description,
                    )
    except Exception:
        pass

    # Priority 3: AGENTS.md
    try:
        agents_file = project_path / "AGENTS.md"
        if agents_file.is_file():
            content = agents_file.read_text(encoding="utf-8", errors="replace").strip()
            if content:
                identity = _parse_agents_md(content)
                if identity and identity.name:
                    return AgentProfile(
                        name=identity.name,
                        archetype=None,
                        source="agents_md",
                        description=identity.description,
                    )
    except Exception:
        pass

    # Priority 4: Directory basename fallback
    return AgentProfile(
        name=_format_directory_name(project_path),
        archetype=None,
        source="directory",
        description=None,
    )


INCLUDE_PATTERN: re.Pattern[str] = re.compile(r"@\[([^\]]+)\]\(([^)]+)\)")


def _safe_is_file(path: Path) -> bool:
    """Returns True if path is an existing regular file/symlink-to-file, False on any OS error."""
    try:
        return path.is_file()
    except Exception:
        return False


def _resolve_include_status(project_path: Path, label: str, raw_path: str) -> ContextIncludeStatus:
    """Resolves a single @[label](path) include passively without raising or mutating disk."""
    resolved_path: Optional[Path] = None
    exists = False
    try:
        expanded = Path(raw_path).expanduser() if raw_path.startswith("~") else Path(raw_path)
        candidate = expanded if expanded.is_absolute() else (project_path / expanded)
        resolved_path = candidate.resolve()
        exists = _safe_is_file(resolved_path)
    except Exception:
        resolved_path = None
        exists = False

    return ContextIncludeStatus(
        label=label,
        raw_path=raw_path,
        resolved_path=resolved_path,
        exists=exists,
    )


def _parse_agents_includes(project_path: Path) -> tuple[ContextIncludeStatus, ...]:
    """Parses @[label](path) includes from AGENTS.md passively, degrading safely on read errors."""
    agents_file = project_path / "AGENTS.md"
    if not _safe_is_file(agents_file):
        return ()
    try:
        content = agents_file.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ()

    results: list[ContextIncludeStatus] = []
    for match in INCLUDE_PATTERN.finditer(content):
        label = match.group(1).strip()
        raw_path = match.group(2).strip()
        if label and raw_path:
            results.append(_resolve_include_status(project_path, label, raw_path))
    return tuple(results)


def _check_skills_manifest(skills_file: Path) -> tuple[bool, Optional[bool]]:
    """Checks existence and JSON object validity of .agents/skills.json without raising."""
    if not _safe_is_file(skills_file):
        return (False, None)
    try:
        raw = skills_file.read_text(encoding="utf-8", errors="replace")
        parsed = json.loads(raw)
        return (True, isinstance(parsed, dict))
    except Exception:
        return (True, False)


def _matches_include_target(inc: ContextIncludeStatus, filename_lower: str, label_lower: str) -> bool:
    """Checks whether an active include resolves to the target context file or label."""
    if not inc.exists:
        return False
    if inc.resolved_path is not None and inc.resolved_path.name.lower() == filename_lower:
        return True
    return inc.label.strip().lower() == label_lower


def inspect_assistant_context(target_project: Path | str) -> AssistantContextSummary:
    """
    Passively inspects Lightweight Native assistant context layers in Target Project:
    - AGENTS.md @[label](path) includes and broken-include detection
    - .agents/rules/01-identity.md, 02-soul.md, 03-handoff.md presence
    - .agents/skills.json presence and JSON validity

    Never mutates files on disk and never raises unhandled exceptions.
    """
    try:
        project_path = Path(target_project)
    except Exception:
        return AssistantContextSummary(
            includes=(),
            broken_includes=(),
            has_identity_rule=False,
            has_soul_rule=False,
            has_handoff_rule=False,
            has_skills_manifest=False,
            skills_manifest_valid=None,
            has_user_include=False,
            has_business_include=False,
        )

    rules_dir = project_path / ".agents" / "rules"
    has_identity_rule = _safe_is_file(rules_dir / "01-identity.md")
    has_soul_rule = _safe_is_file(rules_dir / "02-soul.md")
    has_handoff_rule = _safe_is_file(rules_dir / "03-handoff.md")
    has_skills_manifest, skills_manifest_valid = _check_skills_manifest(
        project_path / ".agents" / "skills.json"
    )

    includes = _parse_agents_includes(project_path)
    broken_includes = tuple(inc for inc in includes if not inc.exists)
    has_user_include = any(_matches_include_target(inc, "user.md", "user") for inc in includes)
    has_business_include = any(
        _matches_include_target(inc, "business.md", "business") for inc in includes
    )

    return AssistantContextSummary(
        includes=includes,
        broken_includes=broken_includes,
        has_identity_rule=has_identity_rule,
        has_soul_rule=has_soul_rule,
        has_handoff_rule=has_handoff_rule,
        has_skills_manifest=has_skills_manifest,
        skills_manifest_valid=skills_manifest_valid,
        has_user_include=has_user_include,
        has_business_include=has_business_include,
    )
