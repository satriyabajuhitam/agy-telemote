from pathlib import Path
import subprocess
import shutil
import yaml
import pytest

ROOT_DIR = Path(__file__).resolve().parent.parent


def test_docker_compose_configuration():
    compose_file = ROOT_DIR / "docker-compose.yml"
    assert compose_file.exists(), "docker-compose.yml must exist"

    raw_text = compose_file.read_text(encoding="utf-8")
    assert "DEFAULT_WORKSPACE_ROOT" not in raw_text, (
        "docker-compose.yml should not contain legacy DEFAULT_WORKSPACE_ROOT"
    )
    assert "${PROJECT_DIR:-/srv/agy-workspaces/default}:${PROJECT_DIR:-/srv/agy-workspaces/default}" in raw_text, (
        "docker-compose.yml must map PROJECT_DIR volume mount"
    )

    data = yaml.safe_load(raw_text)
    assert "services" in data
    assert "agy-telemote" in data["services"]

    service = data["services"]["agy-telemote"]
    assert "volumes" in service
    volumes = service["volumes"]

    expected_mount = "${PROJECT_DIR:-/srv/agy-workspaces/default}:${PROJECT_DIR:-/srv/agy-workspaces/default}"
    assert expected_mount in volumes


def test_install_script_syntax_and_prompts():
    install_file = ROOT_DIR / "install.sh"
    assert install_file.exists(), "install.sh must exist"

    # Verify bash syntax if bash is available
    bash_path = shutil.which("bash")
    if bash_path:
        res = subprocess.run([bash_path, "-n", str(install_file)], capture_output=True, text=True)
        assert res.returncode == 0, f"install.sh has syntax errors: {res.stderr}"

    content = install_file.read_text(encoding="utf-8")
    assert "PROJECT_DIR" in content, "install.sh must guide user about PROJECT_DIR"
    assert "DEFAULT_WORKSPACE_ROOT" not in content, (
        "install.sh should not contain legacy DEFAULT_WORKSPACE_ROOT"
    )
    assert "TELEGRAM_BOT_TOKEN" in content
    assert "TELEGRAM_ALLOWED_USERS" in content


def test_readme_single_project_overhaul():
    readme_file = ROOT_DIR / "README.md"
    assert readme_file.exists(), "README.md must exist"

    content = readme_file.read_text(encoding="utf-8")

    # Environment variables table must contain PROJECT_DIR and not DEFAULT_WORKSPACE_ROOT
    assert "| `PROJECT_DIR` |" in content, "README.md table must list PROJECT_DIR"
    assert "DEFAULT_WORKSPACE_ROOT" not in content, (
        "README.md must not reference DEFAULT_WORKSPACE_ROOT"
    )

    # Legacy commands must be pruned from active table
    assert "- `/new [title]`:" in content
    assert "- `/status`:" in content
    assert "- `/create`:" not in content
    assert "- `/bind`:" not in content
    assert "- `/list`:" not in content

    # Legacy commands note should exist explaining deprecation
    assert "Note on Legacy Commands" in content
    assert "`/create`" in content
    assert "`/bind`" in content
    assert "`/list`" in content

    # Section for forum topics in single-project mode
    assert "How Forum Topics Function in Single-Project Mode" in content

    # Obsolete concepts should be eliminated
    assert "no project" not in content.lower()
    assert "scratch" not in content.lower()
    assert "conversations" not in content.lower()


def test_decisions_record_adr_003():
    decisions_file = ROOT_DIR / "DECISIONS.md"
    assert decisions_file.exists(), "DECISIONS.md must exist"

    content = decisions_file.read_text(encoding="utf-8")
    assert "ADR-003: Lock Gateway to 100% Single-Project Mode" in content
    assert "### Context" in content
    assert "### Decision" in content
    assert "### Consequences" in content
    assert "PROJECT_DIR" in content
    assert "sync_all_topics_workspace" in content
    assert "_PROJECT_ID_CACHE" in content


def test_env_example_cleanliness():
    env_example = ROOT_DIR / ".env.example"
    assert env_example.exists(), ".env.example must exist"

    content = env_example.read_text(encoding="utf-8")
    assert "PROJECT_DIR=" in content
    assert "DEFAULT_WORKSPACE_ROOT" not in content
