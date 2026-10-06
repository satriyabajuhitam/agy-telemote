import pytest
from src.identity import AgentProfile, parse_agent_profile


def test_agent_profile_dataclass_immutability():
    """AgentProfile is a frozen dataclass with expected attributes."""
    profile = AgentProfile(name="Test Agent", archetype="Specialist", source="soul", description="Desc")
    assert profile.name == "Test Agent"
    assert profile.archetype == "Specialist"
    assert profile.source == "soul"
    assert profile.description == "Desc"

    with pytest.raises(Exception):
        profile.name = "Mutated"  # type: ignore


def test_parse_soul_with_name_and_archetype_hyphen(tmp_path):
    """parse_agent_profile extracts name and archetype separated by hyphen from SOUL.md."""
    soul_dir = tmp_path / ".agents" / "identity"
    soul_dir.mkdir(parents=True, exist_ok=True)
    soul_file = soul_dir / "SOUL.md"
    soul_file.write_text(
        "# Identity & Archetype\nContent Lead - Technical Writer\n\n## Demeanor\nFocused.",
        encoding="utf-8",
    )

    profile = parse_agent_profile(tmp_path)
    assert profile.name == "Content Lead"
    assert profile.archetype == "Technical Writer"
    assert profile.source == "soul"


def test_parse_soul_with_key_value_bullets(tmp_path):
    """parse_agent_profile extracts name, archetype, and description from bullet key-values."""
    soul_dir = tmp_path / ".agents" / "identity"
    soul_dir.mkdir(parents=True, exist_ok=True)
    soul_file = soul_dir / "SOUL.md"
    soul_file.write_text(
        "## Identity & Archetype\n"
        "- **Name**: Code Reviewer\n"
        "- **Archetype**: Senior Software Engineer\n"
        "- **Description**: Reviews PRs with strict standards.\n",
        encoding="utf-8",
    )

    profile = parse_agent_profile(tmp_path)
    assert profile.name == "Code Reviewer"
    assert profile.archetype == "Senior Software Engineer"
    assert profile.source == "soul"
    assert profile.description == "Reviews PRs with strict standards."


def test_parse_soul_with_yaml_frontmatter(tmp_path):
    """parse_agent_profile extracts metadata from YAML frontmatter."""
    soul_dir = tmp_path / ".agents" / "identity"
    soul_dir.mkdir(parents=True, exist_ok=True)
    soul_file = soul_dir / "SOUL.md"
    soul_file.write_text(
        "---\n"
        "name: Database Specialist\n"
        "archetype: Storage Engineer\n"
        "description: Maintains SQLite schemas\n"
        "---\n\n"
        "# Soul\nSome extra notes.",
        encoding="utf-8",
    )

    profile = parse_agent_profile(tmp_path)
    assert profile.name == "Database Specialist"
    assert profile.archetype == "Storage Engineer"
    assert profile.source == "soul"
    assert profile.description == "Maintains SQLite schemas"


def test_parse_soul_name_only_heading(tmp_path):
    """parse_agent_profile extracts name without archetype if only title is present."""
    soul_dir = tmp_path / ".agents" / "identity"
    soul_dir.mkdir(parents=True, exist_ok=True)
    soul_file = soul_dir / "SOUL.md"
    soul_file.write_text(
        "# Identity & Archetype\nContent Lead\n\n## Demeanor\nDirect.",
        encoding="utf-8",
    )

    profile = parse_agent_profile(tmp_path)
    assert profile.name == "Content Lead"
    assert profile.archetype is None
    assert profile.source == "soul"


def test_parse_soul_multi_sentence_first_sentence_as_name(tmp_path):
    """parse_agent_profile extracts first sentence as persona name and remaining as description."""
    soul_dir = tmp_path / ".agents" / "identity"
    soul_dir.mkdir(parents=True, exist_ok=True)
    soul_file = soul_dir / "SOUL.md"
    soul_file.write_text(
        "# Soul\n\n"
        "## Identity & Archetype\n"
        "Systems Architect & Engine Specialist. A disciplined technical partner dedicated to gateways.\n",
        encoding="utf-8",
    )

    profile = parse_agent_profile(tmp_path)
    assert profile.name == "Systems Architect & Engine Specialist"
    assert profile.source == "soul"
    assert profile.description == "A disciplined technical partner dedicated to gateways."


def test_parse_fallback_to_agents_md(tmp_path):
    """parse_agent_profile falls back to AGENTS.md when SOUL.md is absent."""
    agents_file = tmp_path / "AGENTS.md"
    agents_file.write_text(
        "# Antigravity Telemote Gateway\n\n"
        "Native Telegram remote gateway bridging Antigravity to Telegram.\n\n"
        "## Agent skills\nIssue tracker details.",
        encoding="utf-8",
    )

    profile = parse_agent_profile(tmp_path)
    assert profile.name == "Antigravity Telemote Gateway"
    assert profile.archetype is None
    assert profile.source == "agents_md"
    assert profile.description == "Native Telegram remote gateway bridging Antigravity to Telegram."


def test_parse_fallback_to_directory_basename(tmp_path):
    """parse_agent_profile falls back to directory basename title-cased when no identity files exist."""
    proj_dir = tmp_path / "multi-agent-orchestrator"
    proj_dir.mkdir()

    profile = parse_agent_profile(proj_dir)
    assert profile.name == "Multi Agent Orchestrator"
    assert profile.archetype is None
    assert profile.source == "directory"
    assert profile.description is None


def test_parse_empty_and_whitespace_files_graceful_fallback(tmp_path):
    """Empty or whitespace-only files gracefully fall back to directory name."""
    soul_dir = tmp_path / ".agents" / "identity"
    soul_dir.mkdir(parents=True, exist_ok=True)
    (soul_dir / "SOUL.md").write_text("   \n\n  ", encoding="utf-8")
    (tmp_path / "AGENTS.md").write_text("", encoding="utf-8")

    profile = parse_agent_profile(tmp_path)
    assert profile.source == "directory"
    assert profile.name == tmp_path.name.replace("-", " ").replace("_", " ").title()


def test_parse_malformed_and_missing_directory_never_raises():
    """Missing paths or invalid strings return a valid AgentProfile without raising."""
    profile = parse_agent_profile("/nonexistent/path/awesome-agent")
    assert isinstance(profile, AgentProfile)
    assert profile.name == "Awesome Agent"
    assert profile.source == "directory"


def test_parse_soul_unicode_and_emojis(tmp_path):
    """parse_agent_profile cleanly handles unicode and emoji characters."""
    soul_dir = tmp_path / ".agents" / "identity"
    soul_dir.mkdir(parents=True, exist_ok=True)
    soul_file = soul_dir / "SOUL.md"
    soul_file.write_text(
        "# Identity & Archetype\n🤖 AI 助手 - 技术专家 🚀\n",
        encoding="utf-8",
    )

    profile = parse_agent_profile(tmp_path)
    assert profile.name == "🤖 AI 助手"
    assert profile.archetype == "技术专家 🚀"
    assert profile.source == "soul"
