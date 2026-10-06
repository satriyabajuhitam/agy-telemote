from dataclasses import dataclass
from pathlib import Path
import re
from typing import Optional


@dataclass(frozen=True)
class AgentProfile:
    name: str
    archetype: Optional[str]
    source: str  # "soul", "agents_md", or "directory"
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


def _parse_frontmatter(content: str) -> Optional[tuple[Optional[str], Optional[str], Optional[str]]]:
    """Extracts (name, archetype, description) from YAML frontmatter if present."""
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
        return name, archetype, description
    return None


def _parse_soul_markdown(content: str) -> tuple[Optional[str], Optional[str], Optional[str]]:
    """Parses soul markdown content extracting name, archetype, and description."""
    # 1. Check YAML frontmatter first
    fm = _parse_frontmatter(content)
    if fm and fm[0]:
        return fm[0], fm[1], fm[2]

    # 2. Look for section under ## Identity & Archetype (or similar headings)
    section_text = ""
    heading_pattern = re.compile(
        r"^#{1,6}\s+(?:Identity\s*&\s*Archetype|Identity|Archetype|Persona)\b.*$",
        re.IGNORECASE | re.MULTILINE,
    )
    match = heading_pattern.search(content)
    if match:
        start_idx = match.end()
        # Find next heading
        next_heading = re.search(r"^#{1,6}\s+", content[start_idx:], re.MULTILINE)
        if next_heading:
            section_text = content[start_idx : start_idx + next_heading.start()]
        else:
            section_text = content[start_idx:]
    else:
        # Fallback to top-level heading if not # Soul
        lines = content.splitlines()
        for idx, line in enumerate(lines):
            line_str = line.strip()
            if line_str.startswith("#"):
                h_text = line_str.lstrip("#").strip()
                if h_text.lower() != "soul":
                    section_text = "\n".join(lines[idx:])
                    break

    if not section_text.strip():
        # Fallback: check entire content excluding # Soul
        cleaned_lines = [
            line_item
            for line_item in content.splitlines()
            if not re.match(r"^#\s+Soul\b", line_item.strip(), re.I)
        ]
        section_text = "\n".join(cleaned_lines)

    # 3. Check for bullet key-value patterns: - **Name**: ... / - **Archetype**: ...
    name: Optional[str] = None
    archetype: Optional[str] = None
    description: Optional[str] = None

    lines = [
        line.strip()
        for line in section_text.splitlines()
        if line.strip() and not line.strip().startswith("<!--")
    ]
    if not lines:
        return None, None, None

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

    if name:
        return name, archetype, description

    # 4. Parse first non-empty line
    first_line = re.sub(r"^[-*]\s+|\d+\.\s+", "", lines[0]).strip()

    # Pattern A: Name - Archetype / Name | Archetype / Name – Archetype
    delim_match = re.split(r"\s+[-–—|]\s+", first_line, maxsplit=1)
    if len(delim_match) == 2:
        name = delim_match[0].strip()
        archetype = delim_match[1].strip().rstrip(".")
        if len(lines) > 1 and not description:
            description = lines[1].strip()
        return name, archetype, description

    # Pattern B: Name (Archetype)
    paren_match = re.match(r"^(.+?)\s*\((.+?)\)\s*$", first_line)
    if paren_match:
        name = paren_match.group(1).strip()
        archetype = paren_match.group(2).strip()
        if len(lines) > 1 and not description:
            description = lines[1].strip()
        return name, archetype, description

    # Pattern C: Name: Archetype
    if ":" in first_line:
        parts = first_line.split(":", 1)
        prefix = parts[0].strip().lower()
        if prefix not in ("note", "warning", "tip", "important"):
            name = parts[0].strip()
            archetype = parts[1].strip().rstrip(".")
            if len(lines) > 1 and not description:
                description = lines[1].strip()
            return name, archetype, description

    # Pattern D: Sentence separation (e.g. "Systems Architect & Engine Specialist. A disciplined...")
    if ". " in first_line:
        sentences = first_line.split(". ", 1)
        name = sentences[0].strip().rstrip(".")
        description = sentences[1].strip()
    else:
        name = first_line.rstrip(".")
        if len(lines) > 1 and not description:
            # Check if second line is archetype or description
            second_line = lines[1].strip()
            if "archetype" in second_line.lower():
                archetype = re.sub(r"^Archetype\s*:\s*", "", second_line, flags=re.I).strip().rstrip(".")
            else:
                description = second_line

    return name, archetype, description


def _parse_agents_md(content: str) -> tuple[Optional[str], Optional[str]]:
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

    return h1_title, intro_line


def parse_agent_profile(target_project: Path | str) -> AgentProfile:
    """
    Passively parses the agent's identity from the Target Project.
    Inspection order:
    1. <target_project>/.agents/identity/SOUL.md (or <target_project>/agent/SOUL.md)
       - Parses '# Identity & Archetype' or frontmatter
       - Extracts persona title / archetype description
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
        soul_candidates = [
            project_path / ".agents" / "identity" / "SOUL.md",
            project_path / "agent" / "SOUL.md",
        ]
        for soul_file in soul_candidates:
            if soul_file.is_file():
                content = soul_file.read_text(encoding="utf-8", errors="replace").strip()
                if content:
                    name, archetype, desc = _parse_soul_markdown(content)
                    if name:
                        return AgentProfile(
                            name=name,
                            archetype=archetype,
                            source="soul",
                            description=desc,
                        )

        # Priority 2: AGENTS.md
        agents_file = project_path / "AGENTS.md"
        if agents_file.is_file():
            content = agents_file.read_text(encoding="utf-8", errors="replace").strip()
            if content:
                h1_title, intro = _parse_agents_md(content)
                if h1_title:
                    return AgentProfile(
                        name=h1_title,
                        archetype=None,
                        source="agents_md",
                        description=intro,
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
