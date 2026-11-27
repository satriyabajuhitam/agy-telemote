from pathlib import Path
import pytest
from src.identity import (
    AgentProfile,
    AssistantContextSummary,
    ContextIncludeStatus,
    inspect_assistant_context,
    parse_agent_profile,
)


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


def test_id_ln_01_identity_rule_precedence_and_all_fields(tmp_path):
    """[ID-LN-01] 01-identity.md takes precedence over SOUL.md and extracts all Lightweight Native fields."""
    rules_dir = tmp_path / ".agents" / "rules"
    rules_dir.mkdir(parents=True, exist_ok=True)
    (rules_dir / "01-identity.md").write_text(
        "---\n"
        "trigger: always_on\n"
        "---\n\n"
        "# Identity\n"
        "- **Name:** Maya\n"
        "- **Role**: Operations Strategist\n"
        "- **Core Domain:** Executive Operations\n"
        "- **Vibe:** Crisp and proactive\n"
        "- **Emoji:** 🧭\n",
        encoding="utf-8",
    )

    soul_dir = tmp_path / ".agents" / "identity"
    soul_dir.mkdir(parents=True, exist_ok=True)
    (soul_dir / "SOUL.md").write_text(
        "# Identity & Archetype\nLegacy Bot - Deprecated Assistant\n",
        encoding="utf-8",
    )

    profile = parse_agent_profile(tmp_path)
    assert profile.source == "identity_rule"
    assert profile.name == "Maya"
    assert profile.archetype == "Operations Strategist"
    assert profile.core_domain == "Executive Operations"
    assert profile.vibe == "Crisp and proactive"
    assert profile.emoji == "🧭"


def test_id_ln_02_four_tier_fallback_and_optional_field_defaults(tmp_path):
    """[ID-LN-02] Projects lacking 01-identity.md fall back cleanly across SOUL.md, AGENTS.md, and directory."""
    proj_soul = tmp_path / "proj-soul"
    (proj_soul / ".agents" / "identity").mkdir(parents=True)
    (proj_soul / ".agents" / "identity" / "SOUL.md").write_text(
        "# Identity & Archetype\nBrand Lead - Creative Director\n",
        encoding="utf-8",
    )

    proj_agents = tmp_path / "proj-agents"
    proj_agents.mkdir()
    (proj_agents / "AGENTS.md").write_text(
        "# Finance Helper\nAssists with quarterly budgets.\n",
        encoding="utf-8",
    )

    proj_dir = tmp_path / "travel-concierge"
    proj_dir.mkdir()

    p_soul = parse_agent_profile(proj_soul)
    assert p_soul.source == "soul"
    assert p_soul.name == "Brand Lead"
    assert p_soul.archetype == "Creative Director"
    assert p_soul.vibe is None
    assert p_soul.emoji is None
    assert p_soul.core_domain is None

    p_agents = parse_agent_profile(proj_agents)
    assert p_agents.source == "agents_md"
    assert p_agents.name == "Finance Helper"
    assert p_agents.description == "Assists with quarterly budgets."
    assert p_agents.vibe is None
    assert p_agents.emoji is None
    assert p_agents.core_domain is None

    p_dir = parse_agent_profile(proj_dir)
    assert p_dir.source == "directory"
    assert p_dir.name == "Travel Concierge"
    assert p_dir.vibe is None
    assert p_dir.emoji is None
    assert p_dir.core_domain is None


def test_edge_id_ln_01_frontmatter_only_or_empty_identity_rule_falls_through(tmp_path):
    """[EDGE-ID-LN-01] Frontmatter-only or empty 01-identity.md falls through cleanly to SOUL.md."""
    proj_fm_only = tmp_path / "fm-only"
    (proj_fm_only / ".agents" / "rules").mkdir(parents=True)
    (proj_fm_only / ".agents" / "rules" / "01-identity.md").write_text(
        "---\ntrigger: always_on\n---\n",
        encoding="utf-8",
    )
    (proj_fm_only / ".agents" / "identity").mkdir(parents=True)
    (proj_fm_only / ".agents" / "identity" / "SOUL.md").write_text(
        "# Identity & Archetype\nFallback Strategist\n",
        encoding="utf-8",
    )

    p1 = parse_agent_profile(proj_fm_only)
    assert p1.source == "soul"
    assert p1.name == "Fallback Strategist"

    proj_empty = tmp_path / "empty-rule"
    (proj_empty / ".agents" / "rules").mkdir(parents=True)
    (proj_empty / ".agents" / "rules" / "01-identity.md").write_text("   \n\n  ", encoding="utf-8")
    (proj_empty / ".agents" / "identity").mkdir(parents=True)
    (proj_empty / ".agents" / "identity" / "SOUL.md").write_text(
        "# Identity & Archetype\nFallback Strategist\n",
        encoding="utf-8",
    )

    p2 = parse_agent_profile(proj_empty)
    assert p2.source == "soul"
    assert p2.name == "Fallback Strategist"


def test_id_ln_03_inspect_assistant_context_active_layers_and_zero_mutation(tmp_path):
    """[ID-LN-03] inspect_assistant_context reports all active layers and valid includes without disk mutation."""
    hub = tmp_path / "hub"
    shared = hub / "shared"
    shared.mkdir(parents=True)
    user_md = shared / "USER.md"
    business_md = shared / "BUSINESS.md"
    user_md.write_text("# User Profile\nName: Alice\n", encoding="utf-8")
    business_md.write_text("# Business Context\nAcme Corp\n", encoding="utf-8")

    agent_dir = hub / "maya"
    rules_dir = agent_dir / ".agents" / "rules"
    rules_dir.mkdir(parents=True)
    (rules_dir / "01-identity.md").write_text("- **Name:** Maya\n", encoding="utf-8")
    (rules_dir / "02-soul.md").write_text("---\ntrigger: always_on\n---\n# Soul\n", encoding="utf-8")
    (rules_dir / "03-handoff.md").write_text("---\ntrigger: always_on\n---\n# Handoff\n", encoding="utf-8")
    (agent_dir / ".agents" / "skills.json").write_text('{"skills": ["research"]}', encoding="utf-8")
    (agent_dir / "AGENTS.md").write_text(
        f"# Maya\n@[User]({user_md})\n@[Business]({business_md})\n",
        encoding="utf-8",
    )

    before_files = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
    before_mtimes = {str(p): p.stat().st_mtime_ns for p in tmp_path.rglob("*")}

    summary = inspect_assistant_context(agent_dir)

    after_files = sorted(str(p.relative_to(tmp_path)) for p in tmp_path.rglob("*"))
    after_mtimes = {str(p): p.stat().st_mtime_ns for p in tmp_path.rglob("*")}
    assert after_files == before_files
    assert after_mtimes == before_mtimes

    assert isinstance(summary, AssistantContextSummary)
    assert summary.has_identity_rule is True
    assert summary.has_soul_rule is True
    assert summary.has_handoff_rule is True
    assert summary.has_skills_manifest is True
    assert summary.skills_manifest_valid is True
    assert summary.has_user_include is True
    assert summary.has_business_include is True
    assert summary.broken_includes == ()
    assert len(summary.includes) == 2
    assert all(isinstance(inc, ContextIncludeStatus) and inc.exists for inc in summary.includes)
    assert summary.includes[0].label == "User"
    assert summary.includes[0].resolved_path == user_md.resolve()
    assert summary.includes[1].label == "Business"
    assert summary.includes[1].resolved_path == business_md.resolve()

    with pytest.raises(Exception):
        summary.has_soul_rule = False  # type: ignore[misc]
    with pytest.raises(Exception):
        summary.includes[0].exists = False  # type: ignore[misc]


def test_edge_id_ln_02_malformed_identity_variants_and_agents_permission_error(tmp_path, monkeypatch):
    """[EDGE-ID-LN-02] Malformed 01-identity.md variants and PermissionError on AGENTS.md degrade safely."""
    # (a) camelCase trigger: alwaysOn
    proj_a = tmp_path / "proj-a"
    (proj_a / ".agents" / "rules").mkdir(parents=True)
    (proj_a / ".agents" / "rules" / "01-identity.md").write_text(
        "---\ntrigger: alwaysOn\n---\n- **Name:** Maya\n",
        encoding="utf-8",
    )
    pa = parse_agent_profile(proj_a)
    assert pa.source == "identity_rule"
    assert pa.name == "Maya"

    # (b1) unclosed frontmatter alongside AGENTS.md
    proj_b1 = tmp_path / "proj-b1"
    (proj_b1 / ".agents" / "rules").mkdir(parents=True)
    (proj_b1 / ".agents" / "rules" / "01-identity.md").write_text(
        "---\ntrigger: always_on\n- **Role:** Analyst\n",
        encoding="utf-8",
    )
    (proj_b1 / "AGENTS.md").write_text("# Backup Helper\nBackup instructions.\n", encoding="utf-8")
    pb1 = parse_agent_profile(proj_b1)
    assert pb1.source == "agents_md"
    assert pb1.name == "Backup Helper"

    # (b2) blank Name alongside populated Role/Vibe
    proj_b2 = tmp_path / "proj-b2"
    (proj_b2 / ".agents" / "rules").mkdir(parents=True)
    (proj_b2 / ".agents" / "rules" / "01-identity.md").write_text(
        "---\ntrigger: always_on\n---\n- **Name:**   \n- **Role:** Analyst\n- **Vibe:** Sharp\n",
        encoding="utf-8",
    )
    (proj_b2 / "AGENTS.md").write_text("# Backup Helper\nBackup instructions.\n", encoding="utf-8")
    pb2 = parse_agent_profile(proj_b2)
    assert pb2.source == "agents_md"
    assert pb2.name == "Backup Helper"

    # (c) PermissionError reading AGENTS.md
    proj_c = tmp_path / "proj-c"
    proj_c.mkdir()
    agents_c = proj_c / "AGENTS.md"
    agents_c.write_text("# Unreadable\n@[User](/tmp/USER.md)\n", encoding="utf-8")

    orig_read_text = Path.read_text

    def guarded_read_text(
        self: Path,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> str:
        if self == agents_c:
            raise PermissionError("Permission denied")
        return orig_read_text(self, encoding=encoding, errors=errors, newline=newline)

    monkeypatch.setattr(Path, "read_text", guarded_read_text)

    pc = parse_agent_profile(proj_c)
    assert pc.source == "directory"
    assert pc.name == "Proj C"

    summary_c = inspect_assistant_context(proj_c)
    assert isinstance(summary_c, AssistantContextSummary)
    assert summary_c.includes == ()
    assert summary_c.broken_includes == ()


def test_err_id_ln_01_permission_error_broken_include_and_corrupt_skills_json(tmp_path, monkeypatch):
    """[ERR-ID-LN-01] PermissionError on 01-identity.md, broken include, and corrupt skills.json degrade safely."""
    rules_dir = tmp_path / ".agents" / "rules"
    rules_dir.mkdir(parents=True)
    id_rule = rules_dir / "01-identity.md"
    id_rule.write_text("- **Name:** Secret\n", encoding="utf-8")
    (rules_dir / "02-soul.md").write_text("# Soul\n", encoding="utf-8")
    (tmp_path / ".agents" / "skills.json").write_text("{corrupt", encoding="utf-8")

    soul_dir = tmp_path / ".agents" / "identity"
    soul_dir.mkdir(parents=True)
    (soul_dir / "SOUL.md").write_text("# Identity & Archetype\nRecovered Persona\n", encoding="utf-8")

    missing_user = "/abs/missing/USER.md"
    (tmp_path / "AGENTS.md").write_text(
        f"# Fallback Title\n@[User]({missing_user})\n",
        encoding="utf-8",
    )

    orig_read_text = Path.read_text

    def guarded_read_text(
        self: Path,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> str:
        if self == id_rule:
            raise PermissionError("Permission denied")
        return orig_read_text(self, encoding=encoding, errors=errors, newline=newline)

    monkeypatch.setattr(Path, "read_text", guarded_read_text)

    profile = parse_agent_profile(tmp_path)
    assert profile.source == "soul"
    assert profile.name == "Recovered Persona"

    summary = inspect_assistant_context(tmp_path)
    assert summary.has_identity_rule is True
    assert summary.has_soul_rule is True
    assert summary.has_handoff_rule is False
    assert summary.has_skills_manifest is True
    assert summary.skills_manifest_valid is False
    assert summary.has_user_include is False
    assert len(summary.broken_includes) == 1
    assert summary.broken_includes[0].raw_path == missing_user
    assert summary.broken_includes[0].exists is False


def test_identity_public_exports_and_crlf_relative_non_object_skills_and_os_errors(tmp_path, monkeypatch):
    """Adversarial edge cases: __all__, CRLF delimiters, relative includes, non-object skills.json, and OS errors."""
    import src.identity as identity_mod

    assert set(identity_mod.__all__) == {
        "AgentProfile",
        "ContextIncludeStatus",
        "AssistantContextSummary",
        "parse_agent_profile",
        "inspect_assistant_context",
    }

    # CRLF frontmatter with trailing spaces, mixed bullet syntax, and dot-only Core Domain
    proj_crlf = tmp_path / "proj-crlf"
    (proj_crlf / ".agents" / "rules").mkdir(parents=True)
    (proj_crlf / ".agents" / "rules" / "01-identity.md").write_bytes(
        b"\xef\xbb\xbf---  \r\ntrigger: always_on  \r\n---  \r\n"
        b"- **Name**: Maya.\r\n"
        b"- **Role:** Operations Lead\r\n"
        b"- **Core Domain:** .\r\n"
        b"- **Vibe:** Crisp\r\n"
    )
    p_crlf = parse_agent_profile(proj_crlf)
    assert p_crlf.source == "identity_rule"
    assert p_crlf.name == "Maya"
    assert p_crlf.archetype == "Operations Lead"
    assert p_crlf.core_domain is None
    assert p_crlf.vibe == "Crisp"

    # Relative includes, directory target include (must fail file check), and non-object JSON in skills.json
    hub = tmp_path / "hub"
    shared = hub / "shared"
    shared.mkdir(parents=True)
    (shared / "USER.md").write_text("# User\n", encoding="utf-8")
    some_dir = shared / "knowledge"
    some_dir.mkdir()

    agent_dir = hub / "assistant-a"
    (agent_dir / ".agents").mkdir(parents=True)
    (agent_dir / ".agents" / "skills.json").write_text('["not-an-object"]', encoding="utf-8")
    (agent_dir / "AGENTS.md").write_text(
        "# Assistant A\n"
        "@[User](../shared/USER.md)\n"
        "@[Knowledge](../shared/knowledge)\n",
        encoding="utf-8",
    )

    summary_rel = inspect_assistant_context(agent_dir)
    assert summary_rel.has_skills_manifest is True
    assert summary_rel.skills_manifest_valid is False
    assert summary_rel.has_user_include is True
    assert len(summary_rel.includes) == 2
    assert summary_rel.includes[0].exists is True
    assert summary_rel.includes[0].resolved_path == (shared / "USER.md").resolve()
    assert summary_rel.includes[1].exists is False
    assert len(summary_rel.broken_includes) == 1
    assert summary_rel.broken_includes[0].raw_path == "../shared/knowledge"

    # PermissionError/OSError across SOUL.md, 02-soul.md, 03-handoff.md, skills.json, and include target
    proj_os = tmp_path / "proj-os-errors"
    (proj_os / ".agents" / "rules").mkdir(parents=True)
    (proj_os / ".agents" / "identity").mkdir(parents=True)
    id_rule = proj_os / ".agents" / "rules" / "01-identity.md"
    soul_rule = proj_os / ".agents" / "rules" / "02-soul.md"
    handoff_rule = proj_os / ".agents" / "rules" / "03-handoff.md"
    soul_legacy = proj_os / ".agents" / "identity" / "SOUL.md"
    skills_file = proj_os / ".agents" / "skills.json"
    user_target = tmp_path / "locked-user.md"

    id_rule.write_text("- **Name:** Locked\n", encoding="utf-8")
    soul_rule.write_text("# Soul\n", encoding="utf-8")
    handoff_rule.write_text("# Handoff\n", encoding="utf-8")
    soul_legacy.write_text("# Identity & Archetype\nLegacy\n", encoding="utf-8")
    skills_file.write_text('{"entries": []}', encoding="utf-8")
    user_target.write_text("# User\n", encoding="utf-8")
    (proj_os / "AGENTS.md").write_text(
        f"# Readable Fallback\n@[User]({user_target})\n",
        encoding="utf-8",
    )

    orig_read_text = Path.read_text
    orig_is_file = Path.is_file

    def guarded_read_text(
        self: Path,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> str:
        if self in (id_rule, soul_legacy):
            raise PermissionError("Permission denied")
        if self == skills_file:
            raise OSError("I/O error")
        return orig_read_text(self, encoding=encoding, errors=errors, newline=newline)

    def guarded_is_file(self: Path) -> bool:
        if self in (soul_rule, handoff_rule, user_target):
            raise PermissionError("Stat denied")
        return orig_is_file(self)

    monkeypatch.setattr(Path, "read_text", guarded_read_text)
    monkeypatch.setattr(Path, "is_file", guarded_is_file)

    profile_os = parse_agent_profile(proj_os)
    assert profile_os.source == "agents_md"
    assert profile_os.name == "Readable Fallback"

    summary_os = inspect_assistant_context(proj_os)
    assert summary_os.has_identity_rule is True
    assert summary_os.has_soul_rule is False
    assert summary_os.has_handoff_rule is False
    assert summary_os.has_skills_manifest is True
    assert summary_os.skills_manifest_valid is False
    assert summary_os.has_user_include is False
    assert len(summary_os.broken_includes) == 1
    assert summary_os.broken_includes[0].resolved_path == user_target.resolve()


