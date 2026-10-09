from dataclasses import dataclass
from pathlib import Path
import re
from typing import Literal, Optional

__all__ = ["AgentProfile", "parse_agent_profile"]


@dataclass(frozen=True)
class AgentProfile:
    name: str
    archetype: Optional[str]
    source: Literal["soul", "agents_md", "directory"]
    description: Optional[str] = None


@dataclass(frozen=True)
class _ParsedIdentity:
    name: Optional[str] = None
    archetype: Optional[str] = None
    description: Optional[str] = None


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


def _parse_bullet_identity(lines: list[str]) -> _ParsedIdentity:
    """Extracts name, archetype, and description from bullet key-value lines."""
    name: Optional[str] = None
    archetype: Optional[str] = None
    description: Optional[str] = None

    for line in lines:
        kv_match = re.match(
            r"^[-*]?\s*(?:\*\*)?(Name|Identity|Persona|Archetype|Description|Title)(?:\*\*)?\s*:\s*(.+)$",
            line,
            re.IGNORECASE,
        )
        if kv_match:
            k = kv_match.group(1).lower()
            v = kv_match.group(2).strip().strip("'\"").rstrip(".")
            if k in ("name", "identity", "persona", "title") and not name:
                name = v
            elif k == "archetype" and not archetype:
                archetype = v
            elif k == "description" and not description:
                description = kv_match.group(2).strip()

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

    section_id = _parse_section_identity(content)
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
    1. <target_project>/.agents/identity/SOUL.md
       - Parses '# Identity & Archetype' or frontmatter
       - Extracts Agent Profile title and archetype description
    2. <target_project>/AGENTS.md
       - Parses primary H1 heading and introductory line
    3. Target project directory name fallback (e.g. 'content-creator' -> 'Content Creator')

    Returns AgentProfile with resolved metadata. Never raises exceptions.
    """
    try:
        project_path = Path(target_project)
    except Exception:
        return AgentProfile(name="Agent", archetype=None, source="directory")

    try:
        # Priority 1: SOUL.md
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

        # Priority 2: AGENTS.md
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

        # Priority 3: Directory basename fallback
        return AgentProfile(
            name=_format_directory_name(project_path),
            archetype=None,
            source="directory",
            description=None,
        )
    except Exception:
        return AgentProfile(
            name=_format_directory_name(project_path),
            archetype=None,
            source="directory",
            description=None,
        )
