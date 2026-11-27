"""Tests for packaging configuration, lightweight dependencies, and distribution archives.

Verifies:
1. pyproject.toml scripts, setuptools package discovery, and optional voice extra.
2. requirements.txt core lightweight dependencies.
3. docker-compose.yml single-project volume mounts and removal of obsolete gateway.db binds.
4. .env.example STT_IDLE_TTL synchronization.
5. Distribution archive (wheel) bundling of src, manage.py, SQL migrations, and systemd templates.
"""

from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import warnings
import zipfile

from setuptools import build_meta

try:
    from setuptools.warnings import SetuptoolsDeprecationWarning
except ImportError:
    SetuptoolsDeprecationWarning = None  # type: ignore

import yaml

try:
    import tomllib
except ImportError:
    import tomli as tomllib  # type: ignore

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_pyproject() -> dict:
    with open(REPO_ROOT / "pyproject.toml", "rb") as f:
        return tomllib.load(f)


def test_pyproject_scripts_entrypoints():
    """Assert pyproject.toml defines console scripts for agy-telemote and agy-telemote-manage."""
    data = _load_pyproject()
    project = data.get("project", {})
    scripts = project.get("scripts", {})

    assert "agy-telemote" in scripts, "pyproject.toml [project.scripts] must define agy-telemote"
    assert scripts["agy-telemote"] == "src.bot:main"

    assert "agy-telemote-manage" in scripts, (
        "pyproject.toml [project.scripts] must define agy-telemote-manage"
    )
    assert scripts["agy-telemote-manage"] == "manage:main"

    # Verify that entrypoint callables actually exist and are callable
    for script_name, target in scripts.items():
        module_path, func_name = target.split(":")
        mod = importlib.import_module(module_path)
        func = getattr(mod, func_name, None)
        assert callable(func), f"Entrypoint {script_name} ({target}) is not callable"


def test_pyproject_license_pep639():
    """Assert pyproject.toml defines license and license-files conforming to PEP 639."""
    data = _load_pyproject()
    project = data.get("project", {})
    license_field = project.get("license")
    assert isinstance(license_field, str), (
        f"pyproject.toml license must be a string per PEP 639, got: {type(license_field).__name__}"
    )
    assert license_field == "MIT", (
        f"pyproject.toml license must specify 'MIT', got: {license_field!r}"
    )

    license_files = project.get("license-files")
    assert isinstance(license_files, list), (
        f"pyproject.toml license-files must be a list per PEP 639, got: {type(license_files).__name__}"
    )
    assert "LICENSE*" in license_files, (
        f"pyproject.toml license-files must include 'LICENSE*', got: {license_files}"
    )


def test_core_dependencies_do_not_include_faster_whisper():
    """Assert faster-whisper is NOT in core dependencies of pyproject.toml."""
    data = _load_pyproject()
    deps = data.get("project", {}).get("dependencies", [])
    for dep in deps:
        canonical_dep = dep.lower().replace("-", "_")
        assert not canonical_dep.startswith("faster_whisper"), (
            f"faster-whisper must not be in core dependencies: {dep}"
        )


def test_voice_optional_dependency_defined():
    """Assert faster-whisper is isolated in optional-dependencies [voice]."""
    data = _load_pyproject()
    optional_deps = data.get("project", {}).get("optional-dependencies", {})
    assert "voice" in optional_deps, (
        "pyproject.toml must define [project.optional-dependencies] voice"
    )
    voice_deps = optional_deps["voice"]
    has_faster_whisper = any(
        d.lower().replace("-", "_").startswith("faster_whisper") for d in voice_deps
    )
    assert has_faster_whisper, "voice extra must contain faster-whisper"
    assert any("faster-whisper>=1.0.0" in d for d in voice_deps)


def test_requirements_txt_does_not_include_faster_whisper():
    """Assert requirements.txt does not declare active faster-whisper dependency."""
    req_path = REPO_ROOT / "requirements.txt"
    assert req_path.is_file(), "requirements.txt must exist"

    content = req_path.read_text(encoding="utf-8")
    for line in content.splitlines():
        line_clean = line.strip()
        if not line_clean or line_clean.startswith("#"):
            continue
        canonical_line = line_clean.lower().replace("-", "_")
        assert not canonical_line.startswith("faster_whisper"), (
            f"Active requirement for faster-whisper found in requirements.txt: {line_clean}"
        )

    # Must document pip install -e .[voice]
    assert ".[voice]" in content, "requirements.txt should document pip install -e .[voice]"


def test_pyproject_setuptools_package_discovery_and_data():
    """Assert setuptools py-modules, packages.find, and package-data are properly declared

    and setuptools package discovery actually discovers src and migrations.
    """
    data = _load_pyproject()
    tool_setuptools = data.get("tool", {}).get("setuptools", {})
    py_modules = tool_setuptools.get("py-modules", [])
    assert "manage" in py_modules, "tool.setuptools.py-modules must include manage"

    packages_find = tool_setuptools.get("packages", {}).get("find", {})
    assert "." in packages_find.get("where", []), "packages.find.where must include '.'"
    include_patterns = packages_find.get("include", [])
    assert any(p.startswith("src") for p in include_patterns), (
        "packages.find.include must include 'src*'"
    )
    assert any(p.startswith("migrations") for p in include_patterns), (
        "packages.find.include must include 'migrations*'"
    )

    # Actively verify setuptools discovery mechanism discovers src and migrations
    from setuptools import find_namespace_packages

    where = packages_find.get("where", ["."])[0]
    discovered = find_namespace_packages(where=where, include=include_patterns)
    assert "src" in discovered, "setuptools must discover 'src' package"
    assert "src.handlers" in discovered, "setuptools must discover 'src.handlers' package"
    assert "migrations" in discovered, "setuptools must discover 'migrations' package"

    package_data = tool_setuptools.get("package-data", {})
    assert "migrations" in package_data, "package-data must declare 'migrations'"
    assert "*.sql" in package_data["migrations"]
    assert "src" in package_data, "package-data must declare 'src'"
    assert any("systemd" in pattern for pattern in package_data["src"])


def test_docker_compose_volume_mounts():
    """Assert docker-compose.yml removes obsolete binds and canonically mounts PROJECT_DIR."""
    dc_path = REPO_ROOT / "docker-compose.yml"
    assert dc_path.is_file(), "docker-compose.yml must exist"

    with open(dc_path, "r", encoding="utf-8") as f:
        dc_data = yaml.safe_load(f)

    services = dc_data.get("services", {})
    assert "agy-telemote" in services, "docker-compose.yml must have agy-telemote service"

    volumes = services["agy-telemote"].get("volumes", [])
    for v in volumes:
        v_str = str(v)
        assert "gateway.db" not in v_str, (
            f"Obsolete gateway.db mount found in docker-compose.yml: {v_str}"
        )
        assert "/app/uploads" not in v_str and "./uploads" not in v_str, (
            f"Obsolete uploads mount found in docker-compose.yml: {v_str}"
        )

    # Must mount PROJECT_DIR canonically
    has_project_dir_mount = any("${PROJECT_DIR" in str(v) for v in volumes)
    assert has_project_dir_mount, "docker-compose.yml must mount ${PROJECT_DIR}:${PROJECT_DIR}"


def test_env_example_stt_idle_ttl():
    """Assert .env.example lists STT_IDLE_TTL=300."""
    env_example_path = REPO_ROOT / ".env.example"
    assert env_example_path.is_file(), ".env.example must exist"

    content = env_example_path.read_text(encoding="utf-8")
    lines = [
        line.strip()
        for line in content.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]

    stt_ttl_lines = [line for line in lines if line.startswith("STT_IDLE_TTL")]
    assert len(stt_ttl_lines) >= 1, "STT_IDLE_TTL setting not found in .env.example"
    stt_line = stt_ttl_lines[0]
    val = stt_line.split("=", 1)[1].strip().strip('"').strip("'")
    assert val == "300", f"STT_IDLE_TTL in .env.example must be 300, got: {val}"


def test_wheel_distribution_bundles_src_migrations_systemd():
    """Build a wheel distribution archive and assert src, manage.py, SQL migrations,

    and systemd templates are properly included without flat module pollution.
    """
    try:
        with tempfile.TemporaryDirectory() as tmp_dist:
            # Build wheel using PEP 517 build backend and capture warnings
            with warnings.catch_warnings(record=True) as recorded_warnings:
                warnings.simplefilter("always")
                wheel_filename = build_meta.build_wheel(tmp_dist)

            # Assert zero SetuptoolsDeprecationWarning during wheel build
            deprecation_warnings = [
                w
                for w in recorded_warnings
                if (
                    SetuptoolsDeprecationWarning is not None
                    and issubclass(w.category, SetuptoolsDeprecationWarning)
                )
                or "SetuptoolsDeprecationWarning" in w.category.__name__
                or "project.license" in str(w.message)
            ]
            assert not deprecation_warnings, (
                f"Unexpected SetuptoolsDeprecationWarning during wheel build: "
                f"{[str(w.message) for w in deprecation_warnings]}"
            )

            wheel_path = Path(tmp_dist) / wheel_filename
            assert wheel_path.is_file(), f"Wheel file not generated: {wheel_path}"

            with zipfile.ZipFile(wheel_path, "r") as zf:
                namelist = zf.namelist()

                # 1. Assert manage.py is in the wheel
                assert "manage.py" in namelist, (
                    "manage.py must be bundled in the distribution archive"
                )

                # 2. Assert src is packaged as a directory/package, NOT flat files in root
                src_modules = [n for n in namelist if n.startswith("src/")]
                assert "src/__init__.py" in namelist, (
                    "src/__init__.py must be present under src/ package root"
                )
                assert "src/bot.py" in namelist, "src/bot.py must be packaged inside src/"
                assert len(src_modules) > 5, "src submodules must be packaged inside src/"

                # Flat files like bot.py or config.py must NOT appear at root of wheel
                assert "bot.py" not in namelist, (
                    "Root must not contain flat bot.py; must be packaged inside src/"
                )
                assert "config.py" not in namelist, (
                    "Root must not contain flat config.py; must be packaged inside src/"
                )

                # 3. Assert SQL migrations are bundled
                migration_files = [
                    n for n in namelist if n.startswith("migrations/") and n.endswith(".sql")
                ]
                disk_migrations = list((REPO_ROOT / "migrations").glob("*.sql"))
                assert len(migration_files) == len(disk_migrations), (
                    f"Expected {len(disk_migrations)} migration files, found in wheel: {migration_files}"
                )
                for dm in disk_migrations:
                    assert f"migrations/{dm.name}" in namelist, (
                        f"Migration {dm.name} missing from distribution wheel"
                    )

                # 4. Assert systemd service units are bundled
                systemd_units = [
                    n for n in namelist if n.startswith("systemd/") and n.endswith(".service")
                ]
                assert len(systemd_units) >= 1, (
                    "systemd service unit missing from distribution wheel"
                )
                assert "systemd/agy-telemote@.service" in namelist, (
                    "agy-telemote@.service must be bundled in the wheel"
                )

                # 5. Assert entry_points.txt registers the CLI commands
                entry_points_files = [n for n in namelist if n.endswith("entry_points.txt")]
                assert len(entry_points_files) == 1, "entry_points.txt missing from wheel dist-info"
                ep_content = zf.read(entry_points_files[0]).decode("utf-8")
                assert "agy-telemote = src.bot:main" in ep_content
                assert "agy-telemote-manage = manage:main" in ep_content

                # 6. Assert METADATA declares License per PEP 639
                metadata_files = [n for n in namelist if n.endswith("METADATA")]
                assert len(metadata_files) == 1, "METADATA missing from wheel dist-info"
                metadata_content = zf.read(metadata_files[0]).decode("utf-8")
                assert (
                    "License: MIT" in metadata_content
                    or "License-Expression: MIT" in metadata_content
                )

                # 7. Assert LICENSE is bundled under dist-info and NOT at root of wheel per PEP 427 / PEP 639
                assert "LICENSE" not in namelist, "LICENSE must not be at root of wheel archive"
                license_files = [
                    n for n in namelist if ".dist-info/" in n and Path(n).name.startswith("LICENSE")
                ]
                assert len(license_files) >= 1, (
                    f"LICENSE file missing from wheel dist-info: {namelist}"
                )
    finally:
        # Clean up any build artifacts generated in repo root
        shutil.rmtree(REPO_ROOT / "build", ignore_errors=True)
        shutil.rmtree(REPO_ROOT / "agy_telemote.egg-info", ignore_errors=True)
        shutil.rmtree(REPO_ROOT / "src" / "agy_telemote.egg-info", ignore_errors=True)


def _build_sdist_isolated(dest_dir: Path) -> Path:
    """Build sdist in an isolated subprocess to prevent distutils state pollution."""
    code = "import sys, setuptools.build_meta as bm\nprint(bm.build_sdist(sys.argv[1]))\n"
    result = subprocess.run(
        [sys.executable, "-c", code, str(dest_dir)],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "SetuptoolsDeprecationWarning" not in result.stderr, (
        f"Unexpected SetuptoolsDeprecationWarning in sdist build stderr: {result.stderr}"
    )
    sdist_name = result.stdout.strip().splitlines()[-1]
    return dest_dir / sdist_name


def test_sdist_distribution_bundles_src_migrations_systemd():
    """Build an sdist distribution archive and assert src, manage.py, SQL migrations,

    and systemd templates are properly included in the source archive.
    """
    try:
        with tempfile.TemporaryDirectory() as tmp_dist:
            sdist_path = _build_sdist_isolated(Path(tmp_dist))
            assert sdist_path.is_file(), f"Sdist file not generated: {sdist_path}"

            with tarfile.open(sdist_path, "r:gz") as tf:
                names = tf.getnames()
                prefix = names[0].split("/")[0] if names else ""

                assert f"{prefix}/manage.py" in names, "manage.py missing from sdist"
                assert f"{prefix}/src/__init__.py" in names, "src/__init__.py missing from sdist"
                assert f"{prefix}/src/bot.py" in names, "src/bot.py must be packaged inside sdist"

                # SQL migrations
                disk_migrations = list((REPO_ROOT / "migrations").glob("*.sql"))
                for dm in disk_migrations:
                    assert f"{prefix}/migrations/{dm.name}" in names, (
                        f"Migration {dm.name} missing from sdist"
                    )

                # Systemd service units
                assert f"{prefix}/systemd/agy-telemote@.service" in names, (
                    "agy-telemote@.service missing from sdist"
                )

                # LICENSE in sdist root
                assert f"{prefix}/LICENSE" in names, f"LICENSE missing from sdist: {names}"

                # PKG-INFO metadata
                pkg_info_file = tf.extractfile(f"{prefix}/PKG-INFO")
                assert pkg_info_file is not None, "PKG-INFO missing from sdist root"
                pkg_info_content = pkg_info_file.read().decode("utf-8")
                assert (
                    "License: MIT" in pkg_info_content
                    or "License-Expression: MIT" in pkg_info_content
                )
    finally:
        shutil.rmtree(REPO_ROOT / "build", ignore_errors=True)
        shutil.rmtree(REPO_ROOT / "agy_telemote.egg-info", ignore_errors=True)
        shutil.rmtree(REPO_ROOT / "src" / "agy_telemote.egg-info", ignore_errors=True)


def test_plugin_manifest_structure():
    """[PLUG-01] Assert assets/plugin-template/plugin.json is valid JSON with required metadata."""
    manifest_path = REPO_ROOT / "assets" / "plugin-template" / "plugin.json"
    assert manifest_path.is_file(), f"plugin.json missing at {manifest_path}"

    with open(manifest_path, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    assert manifest.get("name") == "agy-telemote"
    assert isinstance(manifest.get("description"), str) and len(manifest["description"].strip()) > 0

    prompts = manifest.get("suggestedPrompts")
    assert isinstance(prompts, list), "suggestedPrompts must be a list"
    assert len(prompts) == 3, f"Expected exactly 3 suggestedPrompts, found {len(prompts)}"

    prompts_lower = [p.lower() for p in prompts]
    assert any("status" in p for p in prompts_lower), "Missing suggestedPrompt for status check"
    assert any("restart" in p for p in prompts_lower), "Missing suggestedPrompt for service restart"
    assert any("log" in p and ("tail" in p or "logs" in p) for p in prompts_lower), (
        "Missing suggestedPrompt for log tailing"
    )


def test_plugin_rules_definition_plug_02():
    """[PLUG-02] Assert assets/plugin-template/rules/AGENTS.md defines operational invariants."""
    rules_path = REPO_ROOT / "assets" / "plugin-template" / "rules" / "AGENTS.md"
    assert rules_path.is_file(), f"rules/AGENTS.md missing at {rules_path}"

    content = rules_path.read_text(encoding="utf-8")
    assert len(content.strip()) > 0, "rules/AGENTS.md must not be empty"

    content_lower = content.lower()
    # 1. Home Anchor and PROJECT_DIR storing .gateway/state.db and .env
    assert "home anchor" in content_lower, "rules/AGENTS.md must define PROJECT_DIR as Home Anchor"
    assert "PROJECT_DIR" in content, "rules/AGENTS.md must reference PROJECT_DIR"
    assert ".gateway/state.db" in content, "rules/AGENTS.md must reference .gateway/state.db in Home Anchor"
    assert ".env" in content, "rules/AGENTS.md must reference .env in Home Anchor"

    # 2. Per-Topic Binding Override containment
    assert "WORKSPACE_ROOT" in content, "rules/AGENTS.md must reference WORKSPACE_ROOT"
    assert "ALLOWED_WORKSPACE_ROOTS" in content, "rules/AGENTS.md must reference ALLOWED_WORKSPACE_ROOTS"
    assert "topic binding" in content_lower or "binding override" in content_lower, (
        "rules/AGENTS.md must define Per-Topic Binding Overrides"
    )

    # 3. Per-project upload isolation
    assert ".gateway/uploads" in content, "rules/AGENTS.md must reference .gateway/uploads"
    assert "upload" in content_lower, "rules/AGENTS.md must define upload isolation"

    # 4. Optional strict Single-Project Mode via LOCK_SINGLE_PROJECT=true
    assert "LOCK_SINGLE_PROJECT" in content, "rules/AGENTS.md must reference LOCK_SINGLE_PROJECT"
    assert "single-project mode" in content_lower or "single project mode" in content_lower, (
        "rules/AGENTS.md must document Single-Project Mode"
    )

    # 5. Shared Host Engine isolation
    assert "shared host engine" in content_lower, "rules/AGENTS.md must define Shared Host Engine isolation"

    # 6. Topic thread boundary awareness
    assert (
        "topic thread" in content_lower
        or "thread boundary" in content_lower
        or ("topic" in content_lower and "thread" in content_lower)
    ), "rules/AGENTS.md must define topic thread boundary awareness"

    # 7. Fail-closed allowed user checking
    assert (
        "fail-closed" in content_lower or "fail closed" in content_lower
    ) and "ALLOWED_USERS" in content, (
        "rules/AGENTS.md must define fail-closed allowed user checking with ALLOWED_USERS"
    )

    # 8. Background turn timeout handling
    assert "timeout" in content_lower and (
        "turn" in content_lower or "background" in content_lower
    ), "rules/AGENTS.md must define background turn timeout handling"


# Backwards compatibility alias
test_plugin_rules_definition = test_plugin_rules_definition_plug_02


def test_plugin_rules_policy_compliance_err_plug_01():
    """[ERR-PLUG-01] Operational rules reject unconditional single-project lock and preserve fail-closed invariants."""
    rules_path = REPO_ROOT / "assets" / "plugin-template" / "rules" / "AGENTS.md"
    assert rules_path.is_file(), f"rules/AGENTS.md missing at {rules_path}"

    content = rules_path.read_text(encoding="utf-8")
    content_lower = content.lower()

    # Must NOT unconditionally require all topics to lock to PROJECT_DIR without acknowledging Topic Bindings and LOCK_SINGLE_PROJECT
    assert "lock_single_project" in content_lower, (
        "rules/AGENTS.md must acknowledge LOCK_SINGLE_PROJECT for strict single-project mode"
    )
    assert "topic binding" in content_lower or "binding override" in content_lower or "/bind" in content, (
        "rules/AGENTS.md must acknowledge Topic Bindings rather than locking all topics unconditionally"
    )

    # Must retain explicit fail-closed allowed user checking
    assert "fail-closed" in content_lower or "fail closed" in content_lower, (
        "rules/AGENTS.md must retain explicit fail-closed security posture"
    )
    assert "ALLOWED_USERS" in content, (
        "rules/AGENTS.md must retain ALLOWED_USERS checking"
    )

    # Must retain prohibition against tampering with Shared Host Engine
    assert "shared host engine" in content_lower, (
        "rules/AGENTS.md must retain Shared Host Engine isolation"
    )
    assert "tamper" in content_lower or "modify" in content_lower, (
        "rules/AGENTS.md must prohibit modifying or tampering with shared host engine"
    )


def test_plugin_ops_skill_discovery():
    """[PLUG-03] Assert assets/plugin-template/skills/telemote-ops/SKILL.md defines frontmatter and runbook."""
    skill_path = REPO_ROOT / "assets" / "plugin-template" / "skills" / "telemote-ops" / "SKILL.md"
    assert skill_path.is_file(), f"SKILL.md missing at {skill_path}"

    content = skill_path.read_text(encoding="utf-8")
    assert content.startswith("---"), "SKILL.md must begin with YAML frontmatter delimiter ('---')"

    parts = content.split("---", 2)
    assert len(parts) >= 3, "SKILL.md must contain opening and closing '---' frontmatter delimiters"

    frontmatter = yaml.safe_load(parts[1])
    assert isinstance(frontmatter, dict), "Frontmatter must parse into a YAML mapping"
    assert frontmatter.get("name") == "telemote-ops", (
        f"Frontmatter name must be 'telemote-ops', got: {frontmatter.get('name')}"
    )
    assert (
        isinstance(frontmatter.get("description"), str)
        and len(frontmatter["description"].strip()) > 0
    ), "Frontmatter must contain a non-empty description"

    body = parts[2].lower()
    # 1. Inspect gateway health
    assert "health" in body and ("gateway" in body or "inspect" in body), (
        "SKILL.md must provide instructions to inspect gateway health"
    )
    # 2. Tail bot.log
    assert "bot.log" in body and ("tail" in body or "log" in body), (
        "SKILL.md must provide instructions to tail bot.log"
    )
    # 3. Query service status
    assert ("service status" in body or "status" in body) and (
        "systemctl" in body or "manage.py" in body or "service" in body
    ), "SKILL.md must provide instructions to query service status"


def _create_stub_python(directory: Path, version_str: str = "3.9") -> Path:
    stub = directory / "python3"
    parts = version_str.split(".")
    major = int(parts[0])
    minor = int("".join(c for c in parts[1] if c.isdigit()))
    is_ok = 1 if (major, minor) >= (3, 10) else 0
    script = (
        "#!/bin/sh\n"
        'if [ "$1" = "-c" ]; then\n'
        '    case "$2" in\n'
        f'        *"version_info.major"*) echo "{version_str}" ; exit 0 ;;\n'
        f'        *"version_info >= (3, 10)"*) echo "{is_ok}" ; exit 0 ;;\n'
        "        *) exit 1 ;;\n"
        "    esac\n"
        "fi\n"
        "exit 0\n"
    )
    stub.write_text(script)
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return stub


def _create_stub_agy(directory: Path) -> Path:
    stub = directory / "agy"
    stub.write_text("#!/bin/sh\necho 'Google Antigravity CLI 1.0.0'\nexit 0\n")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
    return stub


def test_preflight_dependencies_python_version_guard(tmp_path):
    """[WIZ-03] Fail with actionable instructions when python3 < 3.10 is detected."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _create_stub_python(fake_bin, "3.9")
    _create_stub_agy(fake_bin)

    install_script = REPO_ROOT / "install.sh"
    env = os.environ.copy()
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    env["AGY_BIN"] = str(fake_bin / "agy")

    res = subprocess.run(
        ["bash", str(install_script)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )

    assert res.returncode != 0, f"Expected non-zero exit code, got {res.returncode}"
    output = f"{res.stdout}\n{res.stderr}".lower()
    assert "3.10" in output
    assert "ubuntu" in output or "debian" in output or "apt" in output
    assert "macos" in output or "brew" in output


def test_preflight_dependencies_python_missing_guard(tmp_path):
    """[WIZ-03] Fail with actionable instructions when python3 binary is missing entirely."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for tool in ["bash", "cat", "dirname", "uname", "sed", "grep"]:
        tool_path = shutil.which(tool)
        if tool_path:
            (fake_bin / tool).symlink_to(tool_path)

    agy_stub = _create_stub_agy(tmp_path)
    install_script = REPO_ROOT / "install.sh"
    env = os.environ.copy()
    env["PATH"] = str(fake_bin)
    env["AGY_BIN"] = str(agy_stub)

    res = subprocess.run(
        ["bash", str(install_script)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )

    assert res.returncode != 0, f"Expected non-zero exit code, got {res.returncode}"
    output = f"{res.stdout}\n{res.stderr}".lower()
    assert "python" in output
    assert "ubuntu" in output or "debian" in output or "apt" in output
    assert "macos" in output or "brew" in output


def test_preflight_dependencies_agy_binary_missing_guard(tmp_path):
    """[WIZ-03] Fail with actionable instructions when agy binary is missing."""
    install_script = REPO_ROOT / "install.sh"
    env = os.environ.copy()
    env["AGY_BIN"] = str(tmp_path / "nonexistent-agy")
    clean_path_dirs = [
        p for p in env.get("PATH", "").split(os.pathsep) if not (Path(p) / "agy").exists()
    ]
    env["PATH"] = os.pathsep.join(clean_path_dirs)

    res = subprocess.run(
        ["bash", str(install_script)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )

    assert res.returncode != 0, f"Expected non-zero exit code, got {res.returncode}"
    output = f"{res.stdout}\n{res.stderr}".lower()
    assert "agy" in output or "antigravity" in output
    assert "ubuntu" in output or "debian" in output or "linux" in output
    assert "macos" in output or "brew" in output or "curl" in output


def test_preflight_dependencies_check_prerequisites_seam(tmp_path):
    """Verify install.sh defines check_prerequisites as an invocable seam."""
    install_script = REPO_ROOT / "install.sh"

    check_type = subprocess.run(
        ["bash", "-c", f". {install_script} && type -t check_prerequisites"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert check_type.returncode == 0
    assert "function" in check_type.stdout.strip()

    env = os.environ.copy()
    env["AGY_BIN"] = str(tmp_path / "nonexistent-agy")
    clean_path_dirs = [
        p for p in env.get("PATH", "").split(os.pathsep) if not (Path(p) / "agy").exists()
    ]
    env["PATH"] = os.pathsep.join(clean_path_dirs)

    check_call = subprocess.run(
        ["bash", "-c", f". {install_script} && check_prerequisites"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert check_call.returncode != 0


def test_preflight_dependencies_ffmpeg_actionable_instructions_when_missing(tmp_path):
    """Verify check_prerequisites outputs actionable installation instructions for ffmpeg."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _create_stub_python(fake_bin, "3.12")
    _create_stub_agy(fake_bin)

    install_script = REPO_ROOT / "install.sh"
    bash_path = shutil.which("bash") or "/bin/bash"
    env = os.environ.copy()
    env["PATH"] = str(fake_bin)
    env["AGY_BIN"] = str(fake_bin / "agy")

    res = subprocess.run(
        [bash_path, "-c", f". {install_script} && check_prerequisites"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )

    output = f"{res.stdout}\n{res.stderr}".lower()
    assert "ffmpeg" in output
    assert "ubuntu" in output or "debian" in output or "apt" in output
    assert "macos" in output or "brew" in output


def test_preflight_dependencies_all_valid_passes(tmp_path):
    """Verify check_prerequisites succeeds when all required dependencies are satisfied."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _create_stub_python(fake_bin, "3.12")
    _create_stub_agy(fake_bin)

    stub_ffmpeg = fake_bin / "ffmpeg"
    stub_ffmpeg.write_text("#!/bin/sh\nexit 0\n")
    stub_ffmpeg.chmod(stub_ffmpeg.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)

    install_script = REPO_ROOT / "install.sh"
    env = os.environ.copy()
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    env["AGY_BIN"] = str(fake_bin / "agy")

    res = subprocess.run(
        ["bash", "-c", f". {install_script} && check_prerequisites"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )

    assert res.returncode == 0
    output = res.stdout
    assert "Terdeteksi Python" in output
    assert "Antigravity CLI terdeteksi" in output
    assert "ffmpeg terdeteksi" in output


def test_preflight_dependencies_both_python_and_agy_missing(tmp_path):
    """[WIZ-03] Fail and report actionable guidance for both missing python and agy."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for tool in ["bash", "cat", "dirname", "uname", "sed", "grep"]:
        tool_path = shutil.which(tool)
        if tool_path:
            (fake_bin / tool).symlink_to(tool_path)

    install_script = REPO_ROOT / "install.sh"
    env = os.environ.copy()
    env["PATH"] = str(fake_bin)
    env["AGY_BIN"] = str(tmp_path / "nonexistent-agy")

    res = subprocess.run(
        ["bash", str(install_script)],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )

    assert res.returncode != 0
    output = f"{res.stdout}\n{res.stderr}".lower()
    assert "python" in output
    assert "agy" in output or "antigravity" in output


def test_preflight_dependencies_explicit_invalid_agy_bin_fails_even_if_in_path(tmp_path):
    """[WIZ-03] Fail when AGY_BIN is explicitly configured to an invalid path, even if agy is in PATH."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _create_stub_python(fake_bin, "3.12")
    _create_stub_agy(fake_bin)

    install_script = REPO_ROOT / "install.sh"
    env = os.environ.copy()
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    env["AGY_BIN"] = str(tmp_path / "custom" / "missing-agy")

    res = subprocess.run(
        ["bash", "-c", f". {install_script} && check_prerequisites"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )

    assert res.returncode != 0
    output = f"{res.stdout}\n{res.stderr}".lower()
    assert "missing-agy" in output or "antigravity" in output


def test_preflight_dependencies_agy_bin_with_spaces_in_path(tmp_path):
    """Verify AGY_BIN path containing spaces resolves and executes cleanly."""
    space_dir = tmp_path / "dir with spaces"
    space_dir.mkdir()
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _create_stub_python(fake_bin, "3.12")
    agy_stub = _create_stub_agy(space_dir)

    stub_ffmpeg = fake_bin / "ffmpeg"
    stub_ffmpeg.write_text("#!/bin/sh\nexit 0\n")
    stub_ffmpeg.chmod(stub_ffmpeg.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)

    install_script = REPO_ROOT / "install.sh"
    env = os.environ.copy()
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    env["AGY_BIN"] = str(agy_stub)

    res = subprocess.run(
        ["bash", "-c", f". {install_script} && check_prerequisites"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )

    assert res.returncode == 0
    assert "Antigravity CLI terdeteksi" in res.stdout


def test_preflight_dependencies_tilde_expansion_in_agy_bin(tmp_path):
    """Verify quoted AGY_BIN starting with ~/ expands properly against HOME."""
    fake_home = tmp_path / "fakehome"
    fake_home_bin = fake_home / ".local" / "bin"
    fake_home_bin.mkdir(parents=True)
    _create_stub_agy(fake_home_bin)

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _create_stub_python(fake_bin, "3.12")

    stub_ffmpeg = fake_bin / "ffmpeg"
    stub_ffmpeg.write_text("#!/bin/sh\nexit 0\n")
    stub_ffmpeg.chmod(stub_ffmpeg.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)

    install_script = REPO_ROOT / "install.sh"
    env = os.environ.copy()
    env["HOME"] = str(fake_home)
    env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
    env["AGY_BIN"] = "~/.local/bin/agy"

    res = subprocess.run(
        ["bash", "-c", f". {install_script} && check_prerequisites"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )

    assert res.returncode == 0
    assert "Antigravity CLI terdeteksi" in res.stdout


def test_preflight_dependencies_semver_patch_versions(tmp_path):
    """Verify version parsing handles standard 3-part semver strings like 3.10.12 or 3.9.18."""
    fake_bin_ok = tmp_path / "bin_ok"
    fake_bin_ok.mkdir()
    _create_stub_python(fake_bin_ok, "3.10.12")
    _create_stub_agy(fake_bin_ok)

    stub_ffmpeg = fake_bin_ok / "ffmpeg"
    stub_ffmpeg.write_text("#!/bin/sh\nexit 0\n")
    stub_ffmpeg.chmod(stub_ffmpeg.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)

    install_script = REPO_ROOT / "install.sh"
    env = os.environ.copy()
    env["PATH"] = f"{fake_bin_ok}:{env.get('PATH', '')}"
    env["AGY_BIN"] = str(fake_bin_ok / "agy")

    res = subprocess.run(
        ["bash", "-c", f". {install_script} && check_prerequisites"],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    assert "Terdeteksi Python" in res.stdout


def test_readme_structure_doc_01():
    """Assert README.md contains the required user-first section hierarchy [DOC-01]."""
    readme_path = REPO_ROOT / "README.md"
    assert readme_path.exists(), "README.md must exist at repository root"
    content = readme_path.read_text(encoding="utf-8")

    required_headings = [
        "3-Minute Quickstart",
        "Antigravity Workspace Plugin Integration",
        "Telegram User Guide",
        "Updating & Maintenance",
        "Uninstall & Teardown",
        "Configuration & Troubleshooting",
    ]

    for heading in required_headings:
        assert (
            f"## {heading}" in content
            or f"## ⚡ {heading}" in content
            or f"## 🧩 {heading}" in content
            or f"## 📱 {heading}" in content
            or f"## 🔄 {heading}" in content
            or f"## 🛑 {heading}" in content
            or f"## 🔧 {heading}" in content
            or heading in content
        ), f"README.md must contain section heading: {heading}"

    assert ".agents/plugins/agy-telemote" in content, (
        "README.md must reference .agents/plugins/agy-telemote"
    )

    assert "/new" in content, "README.md Telegram User Guide must document /new"
    assert "voice note" in content.lower(), "README.md must document voice notes"
    assert "milestone" in content.lower(), "README.md must document milestone updates"

    required_env_vars = [
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_ALLOWED_USERS",
        "PROJECT_DIR",
        "DEFAULT_MODEL",
        "MAX_CONCURRENT_AGENTS",
        "STT_IDLE_TTL",
    ]
    for var in required_env_vars:
        assert f"`{var}`" in content, f"README.md must document environment variable: {var}"


def test_readme_commands_doc_02():
    """Assert all CLI command examples in README.md strictly match install.sh and manage.py [DOC-02]."""
    import shlex
    import manage

    readme_path = REPO_ROOT / "README.md"
    content = readme_path.read_text(encoding="utf-8")

    assert "./install.sh" in content or "install.sh" in content, "README.md must document install.sh"
    assert "manage.py attach" in content, "README.md must document manage.py attach"
    assert "manage.py update" in content, "README.md must document manage.py update"
    assert "manage.py teardown" in content, "README.md must document manage.py teardown"
    assert "--purge-data" in content, "README.md must document --purge-data flag for teardown"

    lines = content.splitlines()
    in_code_block = False
    code_blocks = []
    current_block = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            if not in_code_block:
                lang = stripped.lstrip("`").strip().lower()
                if lang in ("bash", "sh", "shell"):
                    in_code_block = True
                    current_block = []
            else:
                in_code_block = False
                code_blocks.append("\n".join(current_block))
                current_block = []
        elif in_code_block:
            current_block.append(line)

    manage_parser = manage.build_parser() if hasattr(manage, "build_parser") else None
    if manage_parser is None:
        manage_parser = manage.main.__globals__.get("build_parser", None)

    validated_commands = 0
    for block in code_blocks:
        clean_lines = []
        continuation = ""
        for rline in block.splitlines():
            line = rline.strip()
            if not line or line.startswith("#"):
                continue
            if line.endswith("\\"):
                continuation += line[:-1].strip() + " "
            else:
                full_line = continuation + line
                continuation = ""
                clean_lines.append(full_line)

        for line in clean_lines:
            if "manage.py" in line:
                tokens = shlex.split(line)
                manage_idx = -1
                for i, tok in enumerate(tokens):
                    if tok.endswith("manage.py"):
                        manage_idx = i
                        break
                if manage_idx != -1 and manage_parser is not None:
                    cli_args = tokens[manage_idx + 1:]
                    filtered_args = []
                    for arg in cli_args:
                        if arg.startswith("<") and arg.endswith(">"):
                            if "slug" in arg or "name" in arg:
                                filtered_args.append("test-agent")
                            elif "dir" in arg or "path" in arg:
                                filtered_args.append("/tmp/test-project")
                            else:
                                filtered_args.append("dummy-val")
                        elif arg == "[--purge-data]":
                            filtered_args.append("--purge-data")
                        elif arg.startswith("[") and arg.endswith("]"):
                            continue
                        else:
                            filtered_args.append(arg)
                    if filtered_args:
                        try:
                            parsed = manage_parser.parse_args(filtered_args)
                            assert parsed.command is not None
                            validated_commands += 1
                        except SystemExit as exc:
                            raise AssertionError(
                                f"Command syntax in README failed validation: '{line}' -> args {filtered_args}"
                            ) from exc

    assert validated_commands > 0, "At least one manage.py CLI example must be validated from README.md"


def test_readme_config_doc_03():
    """Assert README.md contains exhaustive configuration reference and troubleshooting recipes [DOC-03]."""
    readme_path = REPO_ROOT / "README.md"
    assert readme_path.exists(), "README.md must exist at repository root"
    content = readme_path.read_text(encoding="utf-8")

    assert "### Configuration Reference" in content, "README.md must contain 'Configuration Reference' subsection"

    required_env_vars = [
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_ALLOWED_USERS",
        "PROJECT_DIR",
        "DEFAULT_MODEL",
        "MAX_CONCURRENT_AGENTS",
        "STT_IDLE_TTL",
        "AGY_AGENT",
        "AGY_ENV_FILE",
        "AGY_BIN",
        "BRAIN_DIR",
        "ANTIGRAVITY_LS_ADDRESS",
        "ANTIGRAVITY_CSRF_TOKEN",
        "WHISPER_MODEL",
        "WHISPER_DEVICE",
        "WHISPER_COMPUTE_TYPE",
        "ENABLE_VOICE",
        "DB_PATH",
        "LOG_LEVEL",
    ]

    config_section = content.split("### Configuration Reference", 1)[1].split("### Troubleshooting", 1)[0]
    for var in required_env_vars:
        assert f"`{var}`" in config_section, f"Configuration reference table must document: {var}"

    troubleshooting_section = content.split("### Troubleshooting", 1)[1].split("## 🧪 Testing", 1)[0]
    assert "loginctl enable-linger" in troubleshooting_section, (
        "Troubleshooting must include systemd user session lingering recipe"
    )
    assert "webhook" in troubleshooting_section.lower(), (
        "Troubleshooting must include Telegram webhook vs long-polling conflict recipe"
    )
    assert "chmod 600" in troubleshooting_section or "permission" in troubleshooting_section.lower(), (
        "Troubleshooting must include file permission sanitization recipe"
    )
    assert "retry" in troubleshooting_section.lower() or "timeout" in troubleshooting_section.lower(), (
        "Troubleshooting must include network retry/timeout tuning recipe"
    )


# --- Ticket 09: Setup Wizard Non-Root Onboarding Defaults [WIZ-05] ---

def test_wiz_05_install_sh_copies_env_example_mode_0600_when_env_absent(tmp_path):
    """[WIZ-05] install.sh copies .env.example with mode 0600 when .env is absent."""
    install_script = REPO_ROOT / "install.sh"
    fake_repo = tmp_path / "repo"
    fake_repo.mkdir()
    (fake_repo / "requirements.txt").touch()
    (fake_repo / ".env.example").write_text(
        'WORKSPACE_ROOT="~/agy-workspaces"\nPROJECT_DIR="~/agy-workspaces/default"\n'
    )

    run_cmd = f". {install_script} && setup_env {fake_repo}/.env {fake_repo}/.env.example"
    res = subprocess.run(
        ["bash", "-c", run_cmd],
        cwd=fake_repo,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    created_env = fake_repo / ".env"
    assert created_env.is_file()
    assert stat.S_IMODE(created_env.stat().st_mode) == 0o600
    content = created_env.read_text()
    assert 'WORKSPACE_ROOT="~/agy-workspaces"' in content
    assert 'PROJECT_DIR="~/agy-workspaces/default"' in content


def test_wiz_05_install_sh_warning_guidance_references_home_default_not_srv(tmp_path):
    """[WIZ-05] install.sh warns referencing ~/agy-workspaces/default and NOT /srv/agy-workspaces/tele-space."""
    install_script = REPO_ROOT / "install.sh"
    fake_repo = tmp_path / "repo"
    fake_repo.mkdir()
    (fake_repo / "requirements.txt").touch()
    (fake_repo / ".env.example").write_text(
        'WORKSPACE_ROOT="~/agy-workspaces"\nPROJECT_DIR="~/agy-workspaces/default"\n'
    )
    # Existing .env lacking PROJECT_DIR
    (fake_repo / ".env").write_text('TELEGRAM_BOT_TOKEN="sample"\n')

    run_cmd = f". {install_script} && setup_env {fake_repo}/.env {fake_repo}/.env.example"
    res = subprocess.run(
        ["bash", "-c", run_cmd],
        cwd=fake_repo,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    combined_output = f"{res.stdout}\n{res.stderr}"
    assert "~/agy-workspaces/default" in combined_output
    assert "/srv/agy-workspaces" not in combined_output
    assert "/srv/agy-workspaces/tele-space" not in combined_output


def test_wiz_05_install_sh_tolerates_loginctl_unavailability_without_sudo():
    """[WIZ-05] install.sh registers user systemd units and tolerates loginctl enable-linger unavailability without sudo."""
    install_content = (REPO_ROOT / "install.sh").read_text()
    # Must register user-scoped units
    assert "~/.config/systemd/user/" in install_content
    # Must tolerate loginctl enable-linger without failing
    assert "loginctl enable-linger" in install_content
    assert "|| true" in install_content
    # Must not invoke sudo for linger or service registration
    assert "sudo systemctl" not in install_content
    assert "sudo loginctl" not in install_content


def test_edge_wiz_01_install_sh_preserves_existing_env_and_enforces_0600(tmp_path):
    """[EDGE-WIZ-01] install.sh preserves pre-existing .env contents untouched and enforces 0600 permissions."""
    install_script = REPO_ROOT / "install.sh"
    fake_repo = tmp_path / "repo"
    fake_repo.mkdir()
    (fake_repo / "requirements.txt").touch()
    (fake_repo / ".env.example").write_text(
        'WORKSPACE_ROOT="~/agy-workspaces"\nPROJECT_DIR="~/agy-workspaces/default"\nTELEGRAM_BOT_TOKEN="example_token"\n'
    )

    custom_env_content = (
        "# Custom developer setup\n"
        'WORKSPACE_ROOT="/srv/agy-workspaces/custom"\n'
        'PROJECT_DIR="/srv/agy-workspaces/custom/tele-space"\n'
        'TELEGRAM_BOT_TOKEN="secret_token_12345"\n'
        'TELEGRAM_ALLOWED_USERS="987654321"\n'
    )
    env_file = fake_repo / ".env"
    env_file.write_text(custom_env_content)
    # Pre-condition: Set loose permissions
    env_file.chmod(0o644)
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o644

    run_cmd = f". {install_script} && setup_env {env_file} {fake_repo}/.env.example"
    res = subprocess.run(
        ["bash", "-c", run_cmd],
        cwd=fake_repo,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0
    assert "File " in res.stdout and "sudah ada" in res.stdout
    # Must enforce 0600 permissions
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    # Must preserve exact pre-existing content untouched
    assert env_file.read_text() == custom_env_content

    # Also verify default invocation without positional args: setup_env
    env_file.chmod(0o666)
    run_cmd_default = f". {install_script} && setup_env"
    res_default = subprocess.run(
        ["bash", "-c", run_cmd_default],
        cwd=fake_repo,
        capture_output=True,
        text=True,
    )
    assert res_default.returncode == 0
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    assert env_file.read_text() == custom_env_content


def test_plugin_rules_assistant_hygiene_and_hub_exclusions_plug_ln_01():
    """[PLUG-LN-01] Operational rules document host-first assistant .env hygiene and Reserved Hub Directory exclusions."""
    rules_path = REPO_ROOT / "assets" / "plugin-template" / "rules" / "AGENTS.md"
    assert rules_path.is_file(), f"rules/AGENTS.md missing at {rules_path}"

    content = rules_path.read_text(encoding="utf-8")
    content_lower = content.lower()

    # 1. Host-first .env placement for assistant Target Projects
    assert "~/.config/agy-telemote/<slug>.env" in content, (
        "rules/AGENTS.md must document ~/.config/agy-telemote/<slug>.env for assistant Target Projects"
    )
    assert "environments/<slug>.env" in content, (
        "rules/AGENTS.md must document environments/<slug>.env for assistant Target Projects"
    )
    assert "assistant" in content_lower and "git target project" in content_lower, (
        "rules/AGENTS.md must state host-first .env storage rather than inside the assistant's Git Target Project"
    )

    # 2. Reserved Hub Directories (shared/, exchange/) excluded from Per-Topic Binding Overrides
    assert "reserved hub director" in content_lower, (
        "rules/AGENTS.md must document Reserved Hub Directories"
    )
    assert "assistant hub" in content_lower, (
        "rules/AGENTS.md must reference Assistant Hub context for Reserved Hub Directories"
    )
    assert "shared/" in content and "exchange/" in content, (
        "rules/AGENTS.md must list shared/ and exchange/ as Reserved Hub Directories"
    )
    assert "excluded" in content_lower and (
        "per-topic binding override" in content_lower or "topic binding" in content_lower
    ), "rules/AGENTS.md must document that Reserved Hub Directories are excluded from Per-Topic Binding Overrides"


def test_plugin_rules_assistant_fail_closed_err_plug_ln_01():
    """[ERR-PLUG-LN-01] Operational rules preserve all baseline invariants without mandating local .env in assistant Target Projects."""
    # Preserve all baseline [PLUG-02] and [ERR-PLUG-01] assertions
    test_plugin_rules_definition_plug_02()
    test_plugin_rules_policy_compliance_err_plug_01()

    rules_path = REPO_ROOT / "assets" / "plugin-template" / "rules" / "AGENTS.md"
    content = rules_path.read_text(encoding="utf-8")
    content_lower = content.lower()

    required_tokens = [
        "Home Anchor",
        "PROJECT_DIR",
        ".gateway/state.db",
        ".env",
        "WORKSPACE_ROOT",
        "ALLOWED_WORKSPACE_ROOTS",
        "LOCK_SINGLE_PROJECT",
        ".gateway/uploads",
        "Shared Host Engine",
        "ALLOWED_USERS",
    ]
    for token in required_tokens:
        assert token in content, f"rules/AGENTS.md missing required baseline token: {token}"

    # Must forbid placing or committing Telegram bot credentials / .env inside assistant Git Target Projects
    assert (
        "never place" in content_lower
        or "never commit" in content_lower
        or "must not" in content_lower
        or "prohibit" in content_lower
    ) and (
        "telegram bot credentials" in content_lower
        or "bot token" in content_lower
    ) and "git target project" in content_lower, (
        "rules/AGENTS.md must prohibit placing or committing Telegram bot credentials inside assistant Git Target Projects"
    )

    import re

    assert not re.search(
        r"(?:must|should|place|store|commit)\s+(?:telegram\s+bot\s+credentials|\.env)\s+inside\s+(?:the\s+)?assistant(?:'s)?\s+git\s+target\s+project",
        content_lower,
    ), "rules/AGENTS.md must not instruct agents to place or commit Telegram bot credentials inside assistant Git Target Projects"


def test_readme_assistant_cli_doc_ln_01():
    """[DOC-LN-01] README.md documents --assistant, --lock-single-project, --strict, and manage.py doctor <slug> with valid CLI syntax."""
    import shlex
    import manage

    readme_path = REPO_ROOT / "README.md"
    content = readme_path.read_text(encoding="utf-8")

    # Must document the flags and doctor command in README
    for expected in ("--assistant", "--lock-single-project", "--strict", "manage.py doctor"):
        assert expected in content, f"README.md must document {expected}"

    # Extract bash code blocks
    lines = content.splitlines()
    in_code_block = False
    code_blocks: list[str] = []
    current_block: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("```"):
            if not in_code_block:
                lang = stripped.lstrip("`").strip().lower()
                if lang in ("bash", "sh", "shell"):
                    in_code_block = True
                    current_block = []
            else:
                in_code_block = False
                code_blocks.append("\n".join(current_block))
                current_block = []
        elif in_code_block:
            current_block.append(line)

    parser = manage.build_parser()
    seen_assistant = False
    seen_lock = False
    seen_strict = False
    seen_doctor = False

    for block in code_blocks:
        clean_lines: list[str] = []
        continuation = ""
        for rline in block.splitlines():
            line = rline.strip()
            if not line or line.startswith("#"):
                continue
            if line.endswith("\\"):
                continuation += line[:-1].strip() + " "
            else:
                clean_lines.append(continuation + line)
                continuation = ""

        for line in clean_lines:
            if "manage.py" not in line:
                continue
            tokens = shlex.split(line)
            manage_idx = next(
                (i for i, tok in enumerate(tokens) if tok.endswith("manage.py")),
                -1,
            )
            if manage_idx == -1:
                continue
            cli_args = tokens[manage_idx + 1:]
            filtered_args: list[str] = []
            for arg in cli_args:
                if arg.startswith("<") and arg.endswith(">"):
                    if "slug" in arg or "name" in arg:
                        filtered_args.append("test-agent")
                    elif "dir" in arg or "path" in arg:
                        filtered_args.append("/tmp/test-project")
                    else:
                        filtered_args.append("dummy-val")
                elif arg == "[--purge-data]":
                    filtered_args.append("--purge-data")
                elif arg.startswith("[") and arg.endswith("]"):
                    continue
                else:
                    filtered_args.append(arg)
            if not filtered_args:
                continue
            try:
                parsed = parser.parse_args(filtered_args)
            except SystemExit as exc:
                raise AssertionError(
                    f"Command syntax in README failed manage.build_parser(): '{line}' -> {filtered_args}"
                ) from exc

            if "--assistant" in filtered_args:
                seen_assistant = True
            if "--lock-single-project" in filtered_args:
                seen_lock = True
            if "--strict" in filtered_args:
                seen_strict = True
            if getattr(parsed, "command", None) == "doctor":
                seen_doctor = True

    assert seen_assistant, "README.md bash examples must include --assistant"
    assert seen_lock, "README.md bash examples must include --lock-single-project"
    assert seen_strict, "README.md bash examples must include --strict"
    assert seen_doctor, "README.md bash examples must include manage.py doctor <slug>"


def test_ux02_install_sh_tier_routing_avoids_standalone_unit_on_tier3():
    """[UX-02] install.sh separates Tier 2 standalone enablement from Tier 3 manage.py new/attach flows."""
    install_content = (REPO_ROOT / "install.sh").read_text(encoding="utf-8")
    # Passing CLI arguments to install.sh routes directly to Tier 3 manage.py new without enabling standalone agy-telemote.service
    assert 'if [ "$#" -gt 0 ]' in install_content
    # Interactive mode prompts user choice rather than unconditionally launching manage.py new after enabling agy-telemote.service
    assert "Tier 2" in install_content and "Tier 3" in install_content
    # bash -n syntax remains valid
    bash_path = shutil.which("bash") or "/bin/bash"
    res = subprocess.run([bash_path, "-n", str(REPO_ROOT / "install.sh")], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr





