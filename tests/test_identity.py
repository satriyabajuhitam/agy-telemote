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


def test_parsed_identity_dataclass_defaults_and_frozen():
    from src.identity import _ParsedIdentity

    pi = _ParsedIdentity()
    assert pi.name is None
    assert pi.archetype is None
    assert pi.description is None
    with pytest.raises(Exception):
        pi.name = "mutated"  # type: ignore


def test_parse_frontmatter_identity_returns_parsed_identity():
    from src.identity import _ParsedIdentity, _parse_frontmatter_identity

    content = "---\nname: Specialist\narchetype: Engine Lead\ndescription: Core engine\n---\n# Soul"
    res = _parse_frontmatter_identity(content)
    assert isinstance(res, _ParsedIdentity)
    assert res.name == "Specialist"
    assert res.archetype == "Engine Lead"
    assert res.description == "Core engine"

    assert _parse_frontmatter_identity("not frontmatter") is None
    assert _parse_frontmatter_identity("---\nfoo: bar\n---\n") is None


def test_parse_delimiter_pattern_patterns_a_b_c_d():
    from src.identity import _ParsedIdentity, _parse_delimiter_pattern

    # Pattern A: Hyphen, en-dash, em-dash, pipe
    res_a1 = _parse_delimiter_pattern("Lead - Architect")
    assert isinstance(res_a1, _ParsedIdentity)
    assert res_a1.name == "Lead"
    assert res_a1.archetype == "Architect"

    res_a2 = _parse_delimiter_pattern("Lead | Architect")
    assert res_a2.name == "Lead"
    assert res_a2.archetype == "Architect"

    # Pattern B: Parentheses
    res_b = _parse_delimiter_pattern("Lead (Architect)")
    assert res_b.name == "Lead"
    assert res_b.archetype == "Architect"

    # Pattern C: Colon
    res_c = _parse_delimiter_pattern("Lead: Architect")
    assert res_c.name == "Lead"
    assert res_c.archetype == "Architect"

    # Pattern D: Sentence separation
    res_d1 = _parse_delimiter_pattern("Systems Architect. Dedicated to gateways.")
    assert res_d1.name == "Systems Architect"
    assert res_d1.description == "Dedicated to gateways."

    # Pattern D: Plain name
    res_d2 = _parse_delimiter_pattern("Systems Architect")
    assert res_d2.name == "Systems Architect"
    assert res_d2.archetype is None


def test_parse_section_identity_and_bullets():
    from src.identity import _ParsedIdentity, _parse_section_identity

    bullet_doc = "## Identity & Archetype\n- **Name**: Bot\n- **Archetype**: Helper\n- **Description**: Helps"
    res = _parse_section_identity(bullet_doc)
    assert isinstance(res, _ParsedIdentity)
    assert res.name == "Bot"
    assert res.archetype == "Helper"
    assert res.description == "Helps"


def test_parse_section_identity_multiline_lookahead():
    from src.identity import _parse_section_identity

    # Pattern A with second line description
    doc_a = "## Identity & Archetype\nLead - Architect\nDoes architecture."
    res_a = _parse_section_identity(doc_a)
    assert res_a is not None
    assert res_a.name == "Lead"
    assert res_a.archetype == "Architect"
    assert res_a.description == "Does architecture."

    # Pattern D with second line archetype
    doc_d = "## Identity & Archetype\nSystems Architect\nArchetype: Engine Specialist"
    res_d = _parse_section_identity(doc_d)
    assert res_d is not None
    assert res_d.name == "Systems Architect"
    assert res_d.archetype == "Engine Specialist"


def test_parse_agents_md_returns_parsed_identity():
    from src.identity import _ParsedIdentity, _parse_agents_md

    agents_doc = "# Telemote\nGateway bridge for Telegram\n## Skills"
    res = _parse_agents_md(agents_doc)
    assert isinstance(res, _ParsedIdentity)
    assert res.name == "Telemote"
    assert res.description == "Gateway bridge for Telegram"
    assert res.archetype is None

    assert _parse_agents_md("") is None


def test_parse_soul_markdown_returns_parsed_identity():
    from src.identity import _ParsedIdentity, _parse_soul_markdown

    res = _parse_soul_markdown("# Identity & Archetype\nAgent - Worker\n")
    assert isinstance(res, _ParsedIdentity)
    assert res.name == "Agent"
    assert res.archetype == "Worker"

