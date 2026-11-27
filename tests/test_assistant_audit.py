import os
from pathlib import Path
import stat
import pytest

from src.assistant_audit import (
    FORBIDDEN_PARENT_ENTRIES,
    MAX_EXPANDED_AGENTS_BYTES,
    AssistantAuditReport,
    AuditCheckResult,
    audit_assistant_workspace,
    format_audit_report,
    is_lightweight_native_assistant,
)


def _create_compliant_assistant(
    tmp_path: Path,
    *,
    hub_name: str = "hub",
    assistant_name: str = "maya",
    create_git: bool = True,
    create_gitignore: bool = True,
    gitignore_content: str = ".gateway/\n.env\n",
    user_md_content: str = "# User Profile\nPreferred Name: Boss\n",
    agents_md_content: str | None = None,
    identity_content: str = (
        "---\ntrigger: always_on\n---\n- **Name:** Maya\n- **Role:** Chief of Staff\n"
    ),
    soul_content: str = "---\ntrigger: always_on\n---\n# Soul\nCalm, direct, concise.\n",
    host_env_mode: int = 0o600,
) -> tuple[Path, Path, Path]:
    hub = tmp_path / hub_name
    shared = hub / "shared"
    shared.mkdir(parents=True, exist_ok=True)
    user_md = shared / "USER.md"
    user_md.write_text(user_md_content, encoding="utf-8")

    assistant_dir = hub / assistant_name
    rules_dir = assistant_dir / ".agents" / "rules"
    rules_dir.mkdir(parents=True, exist_ok=True)

    if create_git:
        (assistant_dir / ".git").mkdir(exist_ok=True)
    if create_gitignore:
        (assistant_dir / ".gitignore").write_text(gitignore_content, encoding="utf-8")

    if agents_md_content is None:
        agents_md_content = f"# {assistant_name.title()}\n\n@[User]({user_md.resolve()})\n"
    (assistant_dir / "AGENTS.md").write_text(agents_md_content, encoding="utf-8")
    (rules_dir / "01-identity.md").write_text(identity_content, encoding="utf-8")
    (rules_dir / "02-soul.md").write_text(soul_content, encoding="utf-8")

    host_env_dir = tmp_path / "host_env"
    host_env_dir.mkdir(parents=True, exist_ok=True)
    host_env = host_env_dir / f"{assistant_name}.env"
    host_env.write_text(f"PROJECT_DIR={assistant_dir.resolve()}\nLOCK_SINGLE_PROJECT=true\n", encoding="utf-8")
    os.chmod(host_env, host_env_mode)
    return hub, assistant_dir, host_env


def test_public_exports_constants_and_dataclasses(tmp_path: Path) -> None:
    import src.assistant_audit as audit_mod

    assert audit_mod.__all__ == [
        "MAX_EXPANDED_AGENTS_BYTES",
        "FORBIDDEN_PARENT_ENTRIES",
        "AuditCheckResult",
        "AssistantAuditReport",
        "is_lightweight_native_assistant",
        "audit_assistant_workspace",
        "format_audit_report",
    ]
    assert MAX_EXPANDED_AGENTS_BYTES == 24_000
    assert FORBIDDEN_PARENT_ENTRIES == (
        ".git",
        ".agents",
        ".agent",
        "_agents",
        "_agent",
        "AGENTS.md",
        "GEMINI.md",
    )

    check = AuditCheckResult(name="sample", status="pass", detail="ok")
    report = AssistantAuditReport(
        target_project=tmp_path,
        parent_root=tmp_path.parent,
        checks=(check,),
        is_assistant_workspace=True,
        expanded_agents_bytes=100,
    )
    assert report.ok is True
    assert report.has_failures is False
    assert report.has_warnings is False

    with pytest.raises(Exception):
        check.status = "fail"  # type: ignore[misc]
    with pytest.raises(Exception):
        report.is_assistant_workspace = False  # type: ignore[misc]


def test_dr_ln_01_detection_and_healthy_audit(tmp_path: Path) -> None:
    """[DR-LN-01] Detection classifies assistant vs ordinary vs reserved dirs; healthy audit passes."""
    hub, maya_dir, host_env = _create_compliant_assistant(tmp_path)
    (hub / "exchange").mkdir(parents=True, exist_ok=True)
    # Remove exchange for clean DR-LN-01 baseline without INFO check, test detection on another hub dir
    (hub / "exchange").rmdir()

    # Sibling inside assistant hub without 01-identity.md yet -> still True via hub parent
    writer_dir = hub / "writer"
    writer_dir.mkdir()
    assert is_lightweight_native_assistant(maya_dir) is True
    assert is_lightweight_native_assistant(writer_dir) is True

    # Standalone project with .agents/rules/01-identity.md (no hub parent) -> True
    standalone = tmp_path / "standalone-agent"
    (standalone / ".agents" / "rules").mkdir(parents=True)
    (standalone / ".agents" / "rules" / "01-identity.md").write_text(
        "---\ntrigger: always_on\n---\n- **Name:** Solo\n", encoding="utf-8"
    )
    assert is_lightweight_native_assistant(standalone) is True

    # Ordinary non-hub project -> False
    ordinary = tmp_path / "projects" / "web-app"
    ordinary.mkdir(parents=True)
    assert is_lightweight_native_assistant(ordinary) is False

    # Reserved Hub Directories and descendants -> False
    (hub / "shared" / "knowledge").mkdir(parents=True)
    (hub / "exchange").mkdir(parents=True)
    assert is_lightweight_native_assistant(hub / "shared") is False
    assert is_lightweight_native_assistant(hub / "shared" / "knowledge") is False
    assert is_lightweight_native_assistant(hub / "exchange") is False

    # Remove shared/knowledge & exchange so DR-LN-01 has pure [PASS] checks
    (hub / "shared" / "knowledge").rmdir()
    (hub / "exchange").rmdir()

    report = audit_assistant_workspace(
        maya_dir,
        host_env_file=host_env,
        check_secret_hygiene=True,
    )
    assert report.is_assistant_workspace is True
    assert report.ok is True
    assert report.has_failures is False
    assert report.has_warnings is False
    assert report.expanded_agents_bytes is not None
    assert report.expanded_agents_bytes <= MAX_EXPANDED_AGENTS_BYTES
    assert all(c.status == "pass" for c in report.checks)

    rendered = format_audit_report(report, strict=False)
    rendered_strict = format_audit_report(report, strict=True)
    assert "[PASS]" in rendered
    assert "[WARN]" not in rendered
    assert "[FAIL]" not in rendered
    assert "[PASS]" in rendered_strict
    assert "[FAIL]" not in rendered_strict


def test_dr_ln_02_passive_permission_grants_info_without_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[DR-LN-02] Passive INFO reminder surfaces when shared/knowledge or exchange exists without mutating IDE files."""
    fake_home = tmp_path / "home"
    gemini_projects = fake_home / ".gemini" / "config" / "projects"
    gemini_projects.mkdir(parents=True)
    ide_json = gemini_projects / "abc.json"
    original_ide_bytes = b'{"workspace": "/tmp/example"}\n'
    ide_json.write_bytes(original_ide_bytes)
    monkeypatch.setenv("HOME", str(fake_home))

    hub, maya_dir, host_env = _create_compliant_assistant(tmp_path)
    (hub / "shared" / "knowledge").mkdir(parents=True)
    (hub / "exchange").mkdir(parents=True)

    report = audit_assistant_workspace(
        maya_dir,
        host_env_file=host_env,
        check_secret_hygiene=True,
    )
    assert report.ok is True
    assert report.has_failures is False
    assert report.has_warnings is False

    info_checks = [c for c in report.checks if c.status == "info"]
    assert len(info_checks) == 1
    assert "permissionGrants" in info_checks[0].detail

    rendered = format_audit_report(report, strict=True)
    assert "[INFO]" in rendered
    assert "permissionGrants" in rendered
    assert ide_json.read_bytes() == original_ide_bytes
    assert list(gemini_projects.iterdir()) == [ide_json]


def test_dr_ln_03_detects_all_lightweight_native_defects(tmp_path: Path) -> None:
    """[DR-LN-03] Compatibility audit records distinct fail checks for every Lightweight Native defect."""
    hub, broken_bot, _ = _create_compliant_assistant(
        tmp_path,
        assistant_name="broken-bot",
        create_git=False,
        agents_md_content="# Broken Bot\nNo includes here.\n" + ("x" * 25_000),
        identity_content="---\ntrigger: alwaysOn\n---\n- **Name:** Broken\n",
    )
    # Remove 02-soul.md
    (broken_bot / ".agents" / "rules" / "02-soul.md").unlink()
    # Add legacy .agents/rules.json
    (broken_bot / ".agents" / "rules.json").write_text('{"rules": []}', encoding="utf-8")
    # Dirty parent hub root with multiple forbidden entries
    (hub / ".git").mkdir()
    (hub / "AGENTS.md").write_text("# Root bleed\n", encoding="utf-8")

    report = audit_assistant_workspace(broken_bot)
    assert report.ok is False
    assert report.has_failures is True
    assert report.expanded_agents_bytes is not None
    assert report.expanded_agents_bytes > MAX_EXPANDED_AGENTS_BYTES

    failed = {c.name: c for c in report.checks if c.status == "fail"}
    assert "git_boundary" in failed
    assert "clean_parent_root" in failed
    assert ".git" in failed["clean_parent_root"].detail
    assert "AGENTS.md" in failed["clean_parent_root"].detail
    assert "no_rules_json" in failed
    assert "agents_md_and_user_include" in failed
    assert "identity_and_soul_rules" in failed
    assert "alwaysOn" in failed["identity_and_soul_rules"].detail
    assert "02-soul.md" in failed["identity_and_soul_rules"].detail
    assert "expanded_agents_budget" in failed


@pytest.mark.parametrize("forbidden_entry", FORBIDDEN_PARENT_ENTRIES)
def test_dr_ln_03_dirty_parent_root_flags_each_forbidden_entry(
    tmp_path: Path, forbidden_entry: str
) -> None:
    hub, maya_dir, _ = _create_compliant_assistant(tmp_path)
    entry_path = hub / forbidden_entry
    if forbidden_entry.endswith(".md"):
        entry_path.write_text("# forbidden\n", encoding="utf-8")
    else:
        entry_path.mkdir()

    report = audit_assistant_workspace(maya_dir)
    assert report.has_failures is True
    parent_check = next(c for c in report.checks if c.name == "clean_parent_root")
    assert parent_check.status == "fail"
    assert forbidden_entry in parent_check.detail


def test_edge_dr_ln_02_secret_hygiene_flags_without_mutation(tmp_path: Path) -> None:
    """[EDGE-DR-LN-02] Secret hygiene flags loose host .env, local .env, and missing .gitignore .env without mutating."""
    _, maya_dir, host_env = _create_compliant_assistant(
        tmp_path,
        gitignore_content=".gateway/\n",
        host_env_mode=0o644,
    )
    local_env = maya_dir / ".env"
    local_env_content = "TELEGRAM_BOT_TOKEN=secret\n"
    local_env.write_text(local_env_content, encoding="utf-8")
    gitignore_path = maya_dir / ".gitignore"

    report = audit_assistant_workspace(
        maya_dir,
        host_env_file=host_env,
        check_secret_hygiene=True,
    )
    assert report.has_failures is True
    assert report.ok is False

    failed = {c.name: c for c in report.checks if c.status == "fail"}
    assert "host_env_permissions" in failed
    assert "no_local_env" in failed
    assert "gitignore_hygiene" in failed

    # Read-only guarantee: no files modified or chmodded
    assert local_env.read_text(encoding="utf-8") == local_env_content
    assert gitignore_path.read_text(encoding="utf-8") == ".gateway/\n"
    assert stat.S_IMODE(host_env.stat().st_mode) == 0o644

    non_strict = format_audit_report(report, strict=False)
    strict = format_audit_report(report, strict=True)
    assert "[WARN]" in non_strict
    assert "[FAIL]" not in non_strict
    assert "[FAIL]" in strict


def test_edge_dr_ln_03_exact_24000_byte_boundary_and_relative_include(tmp_path: Path) -> None:
    """[EDGE-DR-LN-03] Exact 24,000B pass, 24,001B multi-byte UTF-8 fail, and relative include fail."""
    # Case (a): Exact 24,000 UTF-8 bytes after single-pass inline expansion
    hub_a, maya_a, _ = _create_compliant_assistant(tmp_path / "case_a")
    user_a = hub_a / "shared" / "USER.md"
    prefix = "# Maya\n"
    include_line = f"@[User]({user_a.resolve()})\n"
    user_payload = "a" * (MAX_EXPANDED_AGENTS_BYTES - len((prefix + "\n").encode("utf-8")))
    user_a.write_text(user_payload, encoding="utf-8")
    (maya_a / "AGENTS.md").write_text(prefix + include_line, encoding="utf-8")

    report_a = audit_assistant_workspace(maya_a)
    assert report_a.expanded_agents_bytes == 24_000
    assert report_a.ok is True
    budget_a = next(c for c in report_a.checks if c.name == "expanded_agents_budget")
    assert budget_a.status == "pass"

    # Case (b): Exact 24,001 UTF-8 bytes with multi-byte UTF-8 character (char count < 24,000)
    hub_b, maya_b, _ = _create_compliant_assistant(tmp_path / "case_b")
    user_b = hub_b / "shared" / "USER.md"
    # "é" is 2 UTF-8 bytes, "€" is 3 UTF-8 bytes
    prefix_b = "# Maya\n"
    prefix_bytes = len((prefix_b + "\n").encode("utf-8"))
    # Fill remaining bytes so total = 24,001 using multi-byte '€' (3 bytes each) + ASCII 'a'
    remaining = 24_001 - prefix_bytes
    euros = "€" * 5  # 15 bytes, 5 chars
    ascii_pad = "a" * (remaining - 15)
    user_payload_b = euros + ascii_pad
    assert len(prefix_b + user_payload_b + "\n") < 24_000
    user_b.write_text(user_payload_b, encoding="utf-8")
    (maya_b / "AGENTS.md").write_text(f"{prefix_b}@[User]({user_b.resolve()})\n", encoding="utf-8")

    report_b = audit_assistant_workspace(maya_b)
    assert report_b.expanded_agents_bytes == 24_001
    assert report_b.has_failures is True
    budget_b = next(c for c in report_b.checks if c.name == "expanded_agents_budget")
    assert budget_b.status == "fail"

    # Case (c): Relative @[User](../shared/USER.md) pointing to existing file must fail
    _, maya_c, _ = _create_compliant_assistant(
        tmp_path / "case_c",
        agents_md_content="# Maya\n@[User](../shared/USER.md)\n",
    )
    report_c = audit_assistant_workspace(maya_c)
    assert report_c.has_failures is True
    inc_check = next(c for c in report_c.checks if c.name == "agents_md_and_user_include")
    assert inc_check.status == "fail"
    assert "../shared/USER.md" in inc_check.detail


def test_err_dr_ln_02_unreadable_rule_broken_include_and_corrupt_skills_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[ERR-DR-LN-02] PermissionError on rule, broken include, and corrupt skills.json degrade safely."""
    _, maya_dir, _ = _create_compliant_assistant(
        tmp_path,
        agents_md_content="# Maya\n@[User](/abs/missing/USER.md)\n",
    )
    id_rule = maya_dir / ".agents" / "rules" / "01-identity.md"
    skills_json = maya_dir / ".agents" / "skills.json"
    skills_json.write_text("{corrupt", encoding="utf-8")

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

    report = audit_assistant_workspace(maya_dir)
    assert report.has_failures is True
    failed = {c.name: c for c in report.checks if c.status == "fail"}
    assert "identity_and_soul_rules" in failed
    assert "agents_md_and_user_include" in failed
    assert "optional_skills_json" in failed
    # Remaining checks still completed
    check_names = {c.name for c in report.checks}
    assert {"git_boundary", "clean_parent_root", "no_rules_json", "expanded_agents_budget"} <= check_names


def test_err_dr_ln_03_malformed_frontmatter_binary_agents_unreadable_parent_and_symlink_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """[ERR-DR-LN-03] Malformed frontmatter, binary AGENTS.md, unreadable parent, and ELOOP degrade safely."""
    # (a) Unclosed frontmatter in 01-identity.md and empty body in 02-soul.md
    _, maya_a, _ = _create_compliant_assistant(
        tmp_path / "case_a",
        identity_content="---\ntrigger: always_on\nno closing fence",
        soul_content="---\ntrigger: always_on\n---\n   \n",
    )
    report_a = audit_assistant_workspace(maya_a)
    assert report_a.has_failures is True
    rules_check = next(c for c in report_a.checks if c.name == "identity_and_soul_rules")
    assert rules_check.status == "fail"
    assert "01-identity.md" in rules_check.detail
    assert "02-soul.md" in rules_check.detail

    # (b) Non-UTF-8 binary AGENTS.md
    _, maya_b, _ = _create_compliant_assistant(tmp_path / "case_b")
    (maya_b / "AGENTS.md").write_bytes(b"\xff\xfe\x00\x80")
    report_b = audit_assistant_workspace(maya_b)
    assert report_b.has_failures is True
    assert report_b.expanded_agents_bytes is None
    inc_b = next(c for c in report_b.checks if c.name == "agents_md_and_user_include")
    budget_b = next(c for c in report_b.checks if c.name == "expanded_agents_budget")
    assert inc_b.status == "fail"
    assert budget_b.status == "fail"

    # (c) Unreadable parent hub root raising PermissionError on inspection
    hub_c, maya_c, _ = _create_compliant_assistant(tmp_path / "case_c")
    orig_iterdir = Path.iterdir

    def guarded_iterdir(self: Path):  # type: ignore[no-untyped-def]
        if self == hub_c.resolve():
            raise PermissionError("Parent directory unreadable")
        return orig_iterdir(self)

    monkeypatch.setattr(Path, "iterdir", guarded_iterdir)
    report_c = audit_assistant_workspace(maya_c)
    assert report_c.has_failures is True
    parent_c = next(c for c in report_c.checks if c.name == "clean_parent_root")
    assert parent_c.status == "fail"

    # (d) Circular symlink loop (ELOOP) on @[User] include target
    case_d = tmp_path / "case_d"
    loop_a = case_d / "loop_a"
    loop_b = case_d / "loop_b"
    case_d.mkdir(parents=True)
    loop_a.symlink_to(loop_b)
    loop_b.symlink_to(loop_a)
    loop_user = loop_a / "USER.md"
    _, maya_d, _ = _create_compliant_assistant(
        case_d,
        agents_md_content=f"# Maya\n@[User]({loop_user})\n",
    )
    report_d = audit_assistant_workspace(maya_d)
    assert report_d.has_failures is True
    inc_d = next(c for c in report_d.checks if c.name == "agents_md_and_user_include")
    assert inc_d.status == "fail"


def test_additional_edge_cases_worktree_git_single_pass_gitignore_and_target_loop(
    tmp_path: Path,
) -> None:
    """Verify .git file boundary, single-pass include expansion, equivalent .gitignore rules, and target ELOOP."""
    # Worktree/submodule .git file + equivalent .gitignore rules + single-pass nested @[...] inside USER.md
    hub, maya_dir, host_env = _create_compliant_assistant(
        tmp_path / "worktree_hub",
        create_git=False,
        gitignore_content="/.env # secrets\n.gateway",
    )
    (maya_dir / ".git").write_text("gitdir: ../.git/worktrees/maya\n", encoding="utf-8")
    nested_target = hub / "shared" / "NESTED.md"
    nested_target.write_text("SHOULD_NOT_EXPAND " * 2_000, encoding="utf-8")
    user_md = hub / "shared" / "USER.md"
    user_md.write_text(f"# User\n@[Nested]({nested_target.resolve()})\n", encoding="utf-8")
    (hub / "shared" / "knowledge").mkdir(parents=True)

    report = audit_assistant_workspace(
        maya_dir,
        host_env_file=host_env,
        check_secret_hygiene=True,
    )
    assert report.ok is True
    assert report.has_failures is False
    assert report.expanded_agents_bytes is not None
    assert report.expanded_agents_bytes < 500
    assert any(c.status == "info" and "permissionGrants" in c.detail for c in report.checks)

    # Empty include target and non-dict skills.json array must fail
    user_md.write_text("   \n", encoding="utf-8")
    (maya_dir / ".agents" / "skills.json").write_text('["not-an-object"]', encoding="utf-8")
    report_bad = audit_assistant_workspace(maya_dir)
    assert report_bad.has_failures is True
    failed_bad = {c.name: c for c in report_bad.checks if c.status == "fail"}
    assert "agents_md_and_user_include" in failed_bad
    assert "optional_skills_json" in failed_bad

    # Circular symlink on target_project itself degrades safely
    loop_target_a = tmp_path / "target_loop_a"
    loop_target_b = tmp_path / "target_loop_b"
    loop_target_a.symlink_to(loop_target_b)
    loop_target_b.symlink_to(loop_target_a)
    assert is_lightweight_native_assistant(loop_target_a) is False
    loop_report = audit_assistant_workspace(loop_target_a)
    assert loop_report.has_failures is True


def test_shared_gitignore_token_parser_and_frontmatter_splitter() -> None:
    """Verify shared parse_gitignore_tokens and split_yaml_frontmatter helpers handle comments and edge cases."""
    from src.assistant_audit import parse_gitignore_tokens
    from src.identity import split_yaml_frontmatter

    tokens = parse_gitignore_tokens(
        "# full-line comment\n"
        "   \n"
        "  /.gateway/  # inline comment\n"
        ".env* # wildcard env rule\n"
        "# .env\n"
    )
    assert tokens == {"/.gateway/", ".env*"}

    assert split_yaml_frontmatter("plain body\n") == (None, "plain body\n")
    assert split_yaml_frontmatter("---\ntrigger: always_on\n") == (None, None)
    assert split_yaml_frontmatter("\ufeff---\ntrigger: always_on\n---\nbody\n") == (
        ["trigger: always_on"],
        "body",
    )


