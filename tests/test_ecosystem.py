from pathlib import Path
import subprocess
import shutil
import yaml

ROOT_DIR = Path(__file__).resolve().parent.parent


def test_docker_compose_configuration():
    compose_file = ROOT_DIR / "docker-compose.yml"
    assert compose_file.exists(), "docker-compose.yml must exist"

    raw_text = compose_file.read_text(encoding="utf-8")
    assert "DEFAULT_WORKSPACE_ROOT" not in raw_text, (
        "docker-compose.yml should not contain legacy DEFAULT_WORKSPACE_ROOT"
    )
    expected_proj_mount = "${PROJECT_DIR:-${HOME}/agy-workspaces/default}:${PROJECT_DIR:-/home/agyuser/agy-workspaces/default}"
    expected_ws_mount = "${WORKSPACE_ROOT:-${HOME}/agy-workspaces}:${WORKSPACE_ROOT:-/home/agyuser/agy-workspaces}"
    assert expected_proj_mount in raw_text, (
        "docker-compose.yml must map PROJECT_DIR volume mount"
    )
    assert expected_ws_mount in raw_text, (
        "docker-compose.yml must map WORKSPACE_ROOT volume mount"
    )

    data = yaml.safe_load(raw_text)
    assert "services" in data
    assert "agy-telemote" in data["services"]

    service = data["services"]["agy-telemote"]
    assert "volumes" in service
    volumes = service["volumes"]

    assert expected_proj_mount in volumes
    assert expected_ws_mount in volumes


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

    # Legacy commands must be pruned from active table, while restored /bind is documented
    assert "- `/new [title]`:" in content
    assert "- `/bind`:" in content
    assert "- `/status`:" in content
    assert "- `/create`:" not in content
    assert "- `/list`:" not in content

    # Legacy commands note has been removed from README
    assert "Note on Legacy Commands" not in content

    # Section for forum topics in single-project mode
    assert "How Forum Topics Function in Single-Project Mode" in content

    # Obsolete concepts should be eliminated
    assert "no project" not in content.lower()
    assert "scratch" not in content.lower()
    assert "conversations" not in content.lower()
    assert "conversation context" not in content.lower()
    assert "conversation trajectory" not in content.lower()
    assert "conversation history" not in content.lower()


def test_readme_packaging_and_onboarding_overhaul():
    readme_file = ROOT_DIR / "README.md"
    assert readme_file.exists(), "README.md must exist"
    content = readme_file.read_text(encoding="utf-8")

    # 1. Tier 1 (Direct Run) as recommended first step for beginners
    assert "Step 0: Prerequisites & Credentials" in content
    assert "@BotFather" in content
    assert "@userinfobot" in content
    assert "Do not enter your @username" in content or "Do NOT enter your @username" in content

    idx_step0 = content.find("Step 0: Prerequisites & Credentials")
    idx_tier1 = content.find("Tier 1 (Beginner): Direct Run")
    idx_tier2 = content.find("Tier 2 (VPS Standalone)")
    idx_tier3 = content.find("Tier 3 (Advanced): Multi-Agent Fleet Coordinator")

    assert idx_step0 != -1, "README must contain Step 0"
    assert idx_tier1 != -1, "README must contain Tier 1 (Direct Run)"
    assert idx_tier2 != -1, "README must contain Tier 2"
    assert idx_tier3 != -1, "README must contain Tier 3"
    assert idx_step0 < idx_tier1 < idx_tier2 < idx_tier3, (
        "Quick start tiers must be ordered: Step 0 -> Tier 1 -> Tier 2 -> Tier 3"
    )

    # 2. Dual-interface section
    assert "Dual-Interface" in content
    assert "1-on-1" in content
    assert "Supergroup" in content
    assert "Single Continuous Session" in content
    assert "Multi-Topic Parallel Sessions" in content

    # 3. Telegram commands list
    assert "- `/grill_me`:" in content
    assert "- `/teamwork`:" in content
    assert "- `/grill-me`:" not in content
    assert "- `/teamwork-preview`:" not in content

    # 4. Lifecycle commands in manage.py
    assert "./manage.py run <slug>" in content
    assert "./manage.py restart <slug>" in content

    # 5. Voice Transcriber TTL consistently 300s
    assert "300" in content
    assert "20 minutes" not in content
    assert "stt model" not in content.lower()

    # 6. Obsolete touch gateway.db removed
    assert "touch gateway.db" not in content

    # 7. Troubleshooting section with 5 failure modes
    assert "Troubleshooting" in content
    # Mode 1: silent bot / user ID
    assert "TELEGRAM_ALLOWED_USERS" in content
    # Mode 2: voice / ffmpeg
    assert "ffmpeg" in content
    # Mode 3: FileNotFoundError agy / AGY_BIN
    assert "FileNotFoundError" in content or "agy" in content
    assert "AGY_BIN" in content
    # Mode 4: SSH disconnect / loginctl enable-linger
    assert "loginctl enable-linger" in content
    # Mode 5: 409 Conflict
    assert "409 Conflict" in content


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


def test_multi_agent_ecosystem_isolation(tmp_path, monkeypatch):
    import os
    import sys
    import subprocess
    from pathlib import Path

    root_dir = Path(__file__).resolve().parent.parent
    venv_python = sys.executable

    proj_a = tmp_path / "project_a"
    proj_a.mkdir(exist_ok=True)
    soul_dir = proj_a / ".agents" / "identity"
    soul_dir.mkdir(parents=True, exist_ok=True)
    (soul_dir / "SOUL.md").write_text("# Soul\n- **Name**: Agent Alpha\n")

    proj_b = tmp_path / "project_b"
    proj_b.mkdir(exist_ok=True)

    runner_script = tmp_path / "runner.py"
    runner_script.write_text(f"""
import sys
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch
sys.path.insert(0, '{root_dir}')

import src.config as config
import src.bot as bot
from src.handlers import commands

async def run_test():
    with (
        patch('telegram.ext.ExtBot.set_my_commands', new_callable=AsyncMock),
        patch('telegram.ext.ExtBot.get_me', new_callable=AsyncMock) as mock_get_me,
    ):
        mock_me = MagicMock()
        mock_me.has_topics_enabled = True
        mock_me.allows_users_to_create_topics = True
        mock_get_me.return_value = mock_me
        app = bot.build_application()
        await bot.post_init(app)

    update = MagicMock()
    update.effective_user.id = 123
    update.effective_chat.id = 456
    update.message = MagicMock()
    update.message.message_thread_id = 0
    update.message.reply_text = AsyncMock()

    context = MagicMock()

    await commands.start_handler(update, context)
    start_text = update.message.reply_text.call_args[0][0]

    await commands.status_handler(update, context)
    status_text = update.message.reply_text.call_args[0][0]

    print("START:", start_text)
    print("STATUS:", status_text)

    # write to upload dir to verify distinct
    upload_dir = config.GATEWAY_DIR / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    (upload_dir / "test.txt").write_text("ok")

if __name__ == '__main__':
    asyncio.run(run_test())
""")

    mock_home = tmp_path / "mock_home"
    mock_home.mkdir(parents=True, exist_ok=True)
    (mock_home / ".gemini" / "config" / "projects").mkdir(parents=True, exist_ok=True)

    env_a = os.environ.copy()
    env_a["HOME"] = str(mock_home)
    env_a["TELEGRAM_BOT_TOKEN"] = "token_a"
    env_a["PROJECT_DIR"] = str(proj_a)
    env_a["TELEGRAM_ALLOWED_USERS"] = "123"

    env_b = os.environ.copy()
    env_b["HOME"] = str(mock_home)
    env_b["TELEGRAM_BOT_TOKEN"] = "token_b"
    env_b["PROJECT_DIR"] = str(proj_b)
    env_b["TELEGRAM_ALLOWED_USERS"] = "123"

    proc_a = subprocess.Popen([venv_python, str(runner_script)], env=env_a, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)
    proc_b = subprocess.Popen([venv_python, str(runner_script)], env=env_b, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, start_new_session=True)

    out_a, _ = proc_a.communicate(timeout=10)
    out_b, _ = proc_b.communicate(timeout=10)

    assert proc_a.returncode == 0, f"A failed: {out_a}"
    assert proc_b.returncode == 0, f"B failed: {out_b}"

    # Verify each writes solely to its respective .gateway/state.db and .gateway/uploads/
    assert (proj_a / ".gateway" / "state.db").exists()
    assert (proj_b / ".gateway" / "state.db").exists()
    assert (proj_a / ".gateway" / "uploads" / "test.txt").exists()
    assert (proj_b / ".gateway" / "uploads" / "test.txt").exists()

    # Verify /start and /status render distinct persona metadata without cross-talk
    assert "Agent Alpha" in out_a
    assert "project_b" in out_b, f"B output did not contain 'project_b': {out_b}"


def test_readme_threaded_mode_and_domain_terminology():
    """Asserts that README.md documents Threaded Mode setup in @BotFather, eliminates obsolete statements, and handlers strictly use Target Project terminology."""
    readme_file = ROOT_DIR / "README.md"
    assert readme_file.exists(), "README.md must exist"
    content = readme_file.read_text(encoding="utf-8")

    # 1. Threaded Mode documented with BotFather Mini App setup
    assert "Threaded Mode" in content
    assert "Allow users to create topics" in content
    assert "Bot Settings" in content
    assert "Threaded 1-on-1 DM (Recommended)" in content
    assert "Flat 1-on-1 DM (Fallback)" in content
    assert "Telegram Bot API 9.3" in content or "Bot API 9.3" in content

    # 2. Obsolete claims and forbidden domain synonyms eliminated from README
    assert "not supported by telegram" not in content.lower()
    assert "the telegram bot api does not support forum topics in 1-on-1" not in content.lower()
    assert "the telegram bot api does not support forum topics" not in content.lower()
    assert "conversation history" not in content.lower()
    assert "multi-workspace" not in content.lower()
    assert "target project repository" not in content.lower()

    # 3. Canonical Target Project terminology strictly enforced in handlers and bot.py
    topics_source = (ROOT_DIR / "src" / "handlers" / "topics.py").read_text(encoding="utf-8")
    assert "• Target Project:" in topics_source
    assert "• Workspace:" not in topics_source
    assert "check_auth(update)" in topics_source

    bot_source = (ROOT_DIR / "src" / "bot.py").read_text(encoding="utf-8")
    assert "Reset active Session trajectory in this topic" in bot_source
    assert "conversation history" not in bot_source.lower()
    assert "topics workspace" not in bot_source.lower()


def test_commands_strict_canonical_domain_terminology():
    """Asserts that src/handlers/commands.py strictly adheres to domain terminology:
    zero occurrences of forbidden synonyms ('conversation history', 'All conversations',
    'STT Status', 'Whisper STT'), strictly using 'Session' and 'Voice Transcriber'.
    """
    commands_source = (ROOT_DIR / "src" / "handlers" / "commands.py").read_text(encoding="utf-8")

    assert "conversation history" not in commands_source.lower()
    assert "all conversations" not in commands_source.lower()
    assert "stt status" not in commands_source.lower()
    assert "whisper stt" not in commands_source.lower()

    assert "Session" in commands_source
    assert "Voice Transcriber" in commands_source


def test_messages_dead_current_bot_removed():
    """Asserts that mutable module global _current_bot is completely removed from src/handlers/messages.py."""
    messages_source = (ROOT_DIR / "src" / "handlers" / "messages.py").read_text(encoding="utf-8")
    assert "_current_bot" not in messages_source


def test_delete_handler_uses_deliver_text_no_raw_send_message():
    """Asserts that delete_handler uses deliver_text for outbound messages and does not bypass presentation with raw send_message."""
    import ast
    commands_source = (ROOT_DIR / "src" / "handlers" / "commands.py").read_text(encoding="utf-8")
    tree = ast.parse(commands_source)
    for node in ast.walk(tree):
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "delete_handler":
            for subnode in ast.walk(node):
                if isinstance(subnode, ast.Call) and isinstance(subnode.func, ast.Attribute):
                    assert subnode.func.attr != "send_message", (
                        "delete_handler must use deliver_text and not raw send_message"
                    )


def test_no_task_registry_occurrences_in_handlers_and_bot():
    """Asserts that the prohibited domain term 'task_registry' has zero occurrences
    across src/handlers/ and src/bot.py, strictly replaced by topic_queue.
    """
    bot_file = ROOT_DIR / "src" / "bot.py"
    bot_text = bot_file.read_text(encoding="utf-8")
    assert "task_registry" not in bot_text, "Found forbidden term 'task_registry' in src/bot.py"

    handlers_dir = ROOT_DIR / "src" / "handlers"
    for py_file in handlers_dir.glob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        assert "task_registry" not in content, (
            f"Found forbidden term 'task_registry' in {py_file.name}"
        )

    # Also assert zero occurrences across all production source files in src/
    src_dir = ROOT_DIR / "src"
    for py_file in src_dir.rglob("*.py"):
        content = py_file.read_text(encoding="utf-8")
        assert "task_registry" not in content, (
            f"Found forbidden term 'task_registry' in {py_file.relative_to(ROOT_DIR)}"
        )


def test_commands_active_session_preserved_capitalization_standardized():
    """Asserts that 'Active Session preserved' is standardized in src/handlers/commands.py
    with zero occurrences of lowercase 'active session preserved'.
    """
    commands_source = (ROOT_DIR / "src" / "handlers" / "commands.py").read_text(encoding="utf-8")
    assert "Active Session preserved" in commands_source
    assert "active session preserved" not in commands_source


def test_commands_turns_and_topic_session_domain_vocabulary():
    """Asserts that src/handlers/commands.py uses 'Active Turns', 'Queued Turns',
    and canonical 'Topic Session', with zero occurrences of 'Active Agent Tasks' or 'Queued Tasks'.
    """
    commands_source = (ROOT_DIR / "src" / "handlers" / "commands.py").read_text(encoding="utf-8")
    assert "Active Turns" in commands_source
    assert "Queued Turns" in commands_source
    assert "Active Agent Tasks" not in commands_source
    assert "Queued Tasks" not in commands_source
    assert "Start a new Topic Session" in commands_source
    assert "new session topic!" not in commands_source
    commands_lower = commands_source.lower()
    assert "active task" not in commands_lower
    assert "queued task" not in commands_lower
    assert "target_workspace" not in commands_source
    assert "Executing Turn" in commands_source
    assert "Executing turn" not in commands_source


def test_bot_canonical_menu_descriptions_and_logs():
    """Asserts that src/bot.py uses canonical Topic Session, Target Project, Turn,
    and Topic Queue terms across command descriptions and shutdown logs.
    """
    bot_source = (ROOT_DIR / "src" / "bot.py").read_text(encoding="utf-8")
    assert "Start a new Topic Session for this Target Project" in bot_source
    assert "Cancel active Turn or drain Topic Queue" in bot_source
    assert "Delete this topic and permanently purge Session memory" in bot_source
    assert "Shutting down... cancelling active Turns." in bot_source
    assert "active agent tasks" not in bot_source.lower()
    assert "for this project" not in bot_source
    assert "session memory" not in bot_source


def test_topics_handler_canonical_domain_vocabulary_and_logs():
    """Asserts that src/handlers/topics.py uses canonical 'Active Turn' and queued turns
    logging with zero occurrences of 'active agent task' or 'queued tasks'.
    """
    topics_source = (ROOT_DIR / "src" / "handlers" / "topics.py").read_text(encoding="utf-8")
    assert "Active Turn cancelled and %d queued turns drained." in topics_source
    topics_lower = topics_source.lower()
    assert "active agent task" not in topics_lower
    assert "active task" not in topics_lower
    assert "queued task" not in topics_lower


def test_dead_code_pruned_in_tasks_and_topics_tests():
    """Asserts that _TopicKeyDict.__ior__ is pruned and test_truncate_topic_title_utf16_units is removed from test_topics.py."""
    tasks_source = (ROOT_DIR / "src" / "tasks.py").read_text(encoding="utf-8")
    assert "def __ior__" not in tasks_source

    test_topics_source = (ROOT_DIR / "tests" / "test_topics.py").read_text(encoding="utf-8")
    assert "def test_truncate_topic_title_utf16_units" not in test_topics_source


def test_path_03_templates_and_docker_compose_home_alignment():
    """Scenario [PATH-03]: Public templates and Docker Compose align on home-based defaults."""
    # 1. .env.example
    env_example = ROOT_DIR / ".env.example"
    assert env_example.is_file(), ".env.example must exist"
    env_content = env_example.read_text(encoding="utf-8")

    assert "/srv/agy-workspaces" not in env_content, (
        ".env.example must not assign /srv/agy-workspaces as active or commented default"
    )
    assert "/srv does not exist" not in env_content, (
        ".env.example must not claim /srv fallback probing"
    )
    assert 'WORKSPACE_ROOT="~/agy-workspaces"' in env_content, (
        '.env.example must expose WORKSPACE_ROOT="~/agy-workspaces"'
    )
    assert 'PROJECT_DIR="~/agy-workspaces/default"' in env_content, (
        '.env.example must expose PROJECT_DIR="~/agy-workspaces/default"'
    )
    assert "ALLOWED_WORKSPACE_ROOTS" in env_content, (
        ".env.example must expose ALLOWED_WORKSPACE_ROOTS"
    )
    assert 'LOCK_SINGLE_PROJECT="false"' in env_content, (
        '.env.example must expose LOCK_SINGLE_PROJECT="false"'
    )

    # 2. environments/example.env
    example_env = ROOT_DIR / "environments" / "example.env"
    assert example_env.is_file(), "environments/example.env must exist"
    agent_env_content = example_env.read_text(encoding="utf-8")

    assert "/srv/agy-workspaces" not in agent_env_content, (
        "environments/example.env must not assign /srv/agy-workspaces as active or commented default"
    )
    assert 'PROJECT_DIR="~/agy-workspaces/my-agent-workspace"' in agent_env_content or (
        'PROJECT_DIR="~/agy-workspaces/' in agent_env_content
    ), "environments/example.env must use home-based default for PROJECT_DIR"
    assert "DB_PATH=" in agent_env_content and "~/agy-workspaces/" in agent_env_content, (
        "environments/example.env must use home-based default for DB_PATH example"
    )
    assert "WORKSPACE_ROOT" in agent_env_content, (
        "environments/example.env must expose WORKSPACE_ROOT"
    )
    assert "ALLOWED_WORKSPACE_ROOTS" in agent_env_content, (
        "environments/example.env must expose ALLOWED_WORKSPACE_ROOTS"
    )
    assert "LOCK_SINGLE_PROJECT" in agent_env_content, (
        "environments/example.env must expose LOCK_SINGLE_PROJECT"
    )

    # 3. docker-compose.yml
    dc_file = ROOT_DIR / "docker-compose.yml"
    assert dc_file.is_file(), "docker-compose.yml must exist"
    dc_content = dc_file.read_text(encoding="utf-8")

    assert "/srv/agy-workspaces" not in dc_content, (
        "docker-compose.yml must not contain /srv/agy-workspaces mounts"
    )

    expected_ws_mount = (
        "${WORKSPACE_ROOT:-${HOME}/agy-workspaces}:${WORKSPACE_ROOT:-/home/agyuser/agy-workspaces}"
    )
    expected_proj_mount = (
        "${PROJECT_DIR:-${HOME}/agy-workspaces/default}:${PROJECT_DIR:-/home/agyuser/agy-workspaces/default}"
    )

    assert expected_ws_mount in dc_content, (
        f"docker-compose.yml must contain WORKSPACE_ROOT mount: {expected_ws_mount}"
    )
    assert expected_proj_mount in dc_content, (
        f"docker-compose.yml must contain PROJECT_DIR mount: {expected_proj_mount}"
    )

    dc_data = yaml.safe_load(dc_content)
    service_volumes = dc_data["services"]["agy-telemote"]["volumes"]
    assert expected_ws_mount in service_volumes
    assert expected_proj_mount in service_volumes


def test_edge_path_01_home_anchor_encapsulation_and_manage_py_tilde_expansion(monkeypatch, tmp_path):
    """Scenario [EDGE-PATH-01]: Home Anchor encapsulation and manage.py tilde expansion remain intact."""
    import importlib
    import warnings
    from unittest.mock import patch, AsyncMock
    from src import config
    import manage

    # Setup isolated home directory
    fake_home = (tmp_path / "fake_home").resolve()
    fake_home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setattr(config, "USER_HOME_DIR", fake_home)
    monkeypatch.setattr(manage, "USER_HOME_DIR", fake_home)

    try:
        # 1. Test src/config.py Home Anchor encapsulation when PROJECT_DIR has tilde and DB_PATH is unset
        monkeypatch.setenv("PROJECT_DIR", "~/agy-workspaces/default")
        monkeypatch.delenv("DB_PATH", raising=False)
        monkeypatch.delenv("WORKSPACE_ROOT", raising=False)
        importlib.reload(config)

        assert config.PROJECT_DIR == (fake_home / "agy-workspaces" / "default").resolve()
        assert config.GATEWAY_DIR == config.PROJECT_DIR / ".gateway"
        assert config.DB_PATH == config.GATEWAY_DIR / "state.db"
        assert config.UPLOADS_DIR == config.GATEWAY_DIR / "uploads"

        # Deprecated config.DEFAULT_WORKSPACE_ROOT must emit DeprecationWarning and return PROJECT_DIR.parent
        with warnings.catch_warnings(record=True) as recorded_warnings:
            warnings.simplefilter("always")
            legacy_ws = config.DEFAULT_WORKSPACE_ROOT
            assert legacy_ws == config.PROJECT_DIR.parent
            assert any(
                issubclass(w.category, DeprecationWarning)
                and "DEFAULT_WORKSPACE_ROOT is deprecated" in str(w.message)
                for w in recorded_warnings
            )

        # 2. Test src/config.py when DB_PATH is explicitly set with tilde
        monkeypatch.setenv("DB_PATH", "~/agy-workspaces/default/.gateway/state.db")
        importlib.reload(config)
        assert config.DB_PATH == (fake_home / "agy-workspaces" / "default" / ".gateway" / "state.db").resolve()
        assert "~" not in str(config.DB_PATH)

        # 3. Test manage.py _get_agent_db_path tilde expansion with explicit DB_PATH
        env_dir = fake_home / ".config" / "agy-telemote"
        env_dir.mkdir(parents=True, exist_ok=True)
        agent_env_file = env_dir / "test-agent.env"
        agent_env_file.write_text(
            'AGY_AGENT="test-agent"\n'
            'DB_PATH="~/custom-agent/.gateway/state.db"\n',
            encoding="utf-8",
        )

        db_path = manage._get_agent_db_path(agent_env_file)
        expected_db = (fake_home / "custom-agent" / ".gateway" / "state.db").resolve()
        assert db_path == expected_db, f"Expected {expected_db}, got {db_path}"

        # 4. Test manage.py _get_agent_db_path tilde expansion with PROJECT_DIR
        agent_env_file.write_text(
            'AGY_AGENT="test-agent"\n'
            'PROJECT_DIR="~/custom-agent"\n',
            encoding="utf-8",
        )
        db_path_proj = manage._get_agent_db_path(agent_env_file)
        assert db_path_proj == expected_db, f"Expected {expected_db}, got {db_path_proj}"

        # 5. Test manage.py _get_agent_db_path when PROJECT_DIR is omitted but WORKSPACE_ROOT is configured
        agent_env_file.write_text(
            'AGY_AGENT="test-agent"\n'
            'WORKSPACE_ROOT="~/custom-root"\n',
            encoding="utf-8",
        )
        db_path_ws = manage._get_agent_db_path(agent_env_file)
        expected_ws_db = (fake_home / "custom-root" / "default" / ".gateway" / "state.db").resolve()
        assert db_path_ws == expected_ws_db, f"Expected {expected_ws_db}, got {db_path_ws}"

        # 6. Test manage.py cmd_update resolves (WORKSPACE_ROOT / "default") when PROJECT_DIR is omitted
        import argparse
        update_args = argparse.Namespace(slug="test-agent")
        with patch("manage.apply_migrations", new_callable=AsyncMock) as mock_migrate, \
             patch("manage.run_systemctl") as mock_systemctl, \
             patch("manage.subprocess.run") as mock_subproc:
            mock_systemctl.return_value.returncode = 0
            mock_subproc.return_value.returncode = 0
            res = manage.cmd_update(update_args)
            assert res == 0
            mock_migrate.assert_awaited_once_with(expected_ws_db)

        # 7. Test manage.py cmd_teardown expands ~/ against user home directory
        teardown_args = argparse.Namespace(
            slug="test-agent",
            project_dir=None,
            purge_data=False,
        )
        with patch("manage.is_systemd_available", return_value=False), \
             patch("manage.verify_no_runner_processes", return_value=True):
            res_td = manage.cmd_teardown(teardown_args)
            assert res_td == 0
    finally:
        monkeypatch.undo()
        importlib.reload(config)


def test_readme_configuration_reference_doc_03():
    """Scenario [DOC-03]: Configuration Reference Coverage in README.md."""
    readme_file = ROOT_DIR / "README.md"
    assert readme_file.exists(), "README.md must exist"
    content = readme_file.read_text(encoding="utf-8")

    # Locate Configuration Reference section
    assert "### Configuration Reference (`.env`)" in content
    config_section = content.split("### Configuration Reference (`.env`)")[1].split("\n---\n")[0]

    import re

    # Parse table rows: | `VAR` | default | description |
    rows = re.findall(r"\|\s*`([A-Z0-9_]+)`\s*\|\s*([^|]+)\|\s*([^|]+)\|", config_section)
    table_vars = {var: (default.strip(), desc.strip()) for var, default, desc in rows}

    baseline_and_new_vars = [
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_ALLOWED_USERS",
        "WORKSPACE_ROOT",
        "PROJECT_DIR",
        "ALLOWED_WORKSPACE_ROOTS",
        "LOCK_SINGLE_PROJECT",
        "ALLOW_DM_TOPICS",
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

    for var in baseline_and_new_vars:
        assert var in table_vars, f"Variable `{var}` must be documented in Configuration Reference table"

    # WORKSPACE_ROOT default ~/agy-workspaces
    ws_default, ws_desc = table_vars["WORKSPACE_ROOT"]
    assert "~/agy-workspaces" in ws_default

    # ALLOWED_WORKSPACE_ROOTS default empty
    allowed_default, allowed_desc = table_vars["ALLOWED_WORKSPACE_ROOTS"]
    assert any(token in allowed_default.lower() for token in ["empty", "none", "*empty*", "*none*"])

    # LOCK_SINGLE_PROJECT default false
    lock_default, lock_desc = table_vars["LOCK_SINGLE_PROJECT"]
    assert "false" in lock_default.lower()

    # PROJECT_DIR description: default Target Project and Home Anchor hosting .gateway/state.db (locked strictly only when LOCK_SINGLE_PROJECT=true)
    proj_default, proj_desc = table_vars["PROJECT_DIR"]
    assert "Home Anchor" in proj_desc
    assert ".gateway/state.db" in proj_desc
    assert "LOCK_SINGLE_PROJECT" in proj_desc


def test_readme_home_first_quickstart_and_custom_root_doc_04():
    """Scenario [DOC-04] and [ERR-DOC-01]: Home-First Quickstart Examples & Explicit Custom Root Guidance."""
    readme_file = ROOT_DIR / "README.md"
    assert readme_file.exists(), "README.md must exist"
    content = readme_file.read_text(encoding="utf-8")

    # 1. CLI examples in Quickstart / Fleet Coordinator / Workspace Plugin Integration
    # must use public home-based paths (~/agy-workspaces/...) rather than assuming /srv/workspaces/...
    assert "/srv/workspaces" not in content, (
        "README.md CLI examples should not assume /srv/workspaces/ paths"
    )
    assert "python3 manage.py new researcher" in content
    assert "~/agy-workspaces/deep-research" in content
    assert "python3 manage.py attach ~/agy-workspaces/my-app" in content

    # 2. Explain the Home Anchor + Per-Topic Binding Override model alongside optional LOCK_SINGLE_PROJECT=true
    assert "Home Anchor" in content
    assert "Per-Topic Binding" in content or "per-topic binding" in content.lower()
    assert "LOCK_SINGLE_PROJECT" in content

    # 3. Custom /srv-hosted deployments require explicit WORKSPACE_ROOT and PROJECT_DIR in .env
    import re

    srv_guidance_found = (
        re.search(r"/srv[^\n]*require[^\n]*WORKSPACE_ROOT", content, re.IGNORECASE)
        or re.search(r"custom[^\n]*/srv[^\n]*WORKSPACE_ROOT", content, re.IGNORECASE)
        or re.search(r"WORKSPACE_ROOT[^\n]*/srv", content, re.IGNORECASE)
        or "/srv-hosted deployments require explicit" in content
        or "/srv-hosted deployments require explicit `WORKSPACE_ROOT` and `PROJECT_DIR`" in content
    )
    assert srv_guidance_found, (
        "README.md must state that custom /srv-hosted deployments require explicit WORKSPACE_ROOT and PROJECT_DIR in .env"
    )

    # 4. [ERR-DOC-01] Drift guards:
    # Must NOT claim that agy-telemote auto-detects /srv/agy-workspaces implicitly
    assert not re.search(r"auto-detect[^\n]*/srv", content, re.IGNORECASE), (
        "README.md must not claim auto-detection of /srv paths"
    )
    assert not re.search(r"implicitly[^\n]*/srv", content, re.IGNORECASE), (
        "README.md must not claim implicit detection of /srv paths"
    )


def test_readme_claim_guard_err_doc_01():
    """Scenario [ERR-DOC-01]: Documentation Drift Guard Against Implicit /srv Auto-Detection Claims.

    - README.md MUST NOT claim that agy-telemote auto-detects /srv/agy-workspaces implicitly.
    - README.md MUST NOT present unconditional Single-Project Mode as disallowing Topic Bindings
      when LOCK_SINGLE_PROJECT is unset or false.
    """
    readme_file = ROOT_DIR / "README.md"
    assert readme_file.exists(), "README.md must exist"
    content = readme_file.read_text(encoding="utf-8")

    import re

    # 1. Anti-drift: Must NOT claim auto-detection or implicit detection of /srv or /srv/agy-workspaces
    assert not re.search(r"auto-detect[^\n]*/srv", content, re.IGNORECASE), (
        "README.md must not claim auto-detection of /srv paths"
    )
    assert not re.search(r"implicitly[^\n]*/srv", content, re.IGNORECASE), (
        "README.md must not claim implicit detection of /srv paths"
    )
    assert not re.search(r"/srv/agy-workspaces[^\n]*auto-detect", content, re.IGNORECASE), (
        "README.md must not claim /srv/agy-workspaces is auto-detected"
    )

    # 2. Claim guard: Must NOT claim unconditional "100% Single-Project Mode"
    assert not re.search(r"100%\s+Single-Project\s+Mode", content, re.IGNORECASE), (
        "README.md must not claim unconditional '100% Single-Project Mode'"
    )

    # 3. Claim guard: Must NOT present Single-Project Mode as unconditional or disallowing Topic Bindings
    # without LOCK_SINGLE_PROJECT=true
    assert not re.search(r"Under Single-Project Mode \(or when `LOCK_SINGLE_PROJECT=true` is enabled\)", content), (
        "README.md must not present Single-Project Mode as the default/unconditional mode"
    )

    # 4. Positive verification: Must document Home Anchor + Per-Topic Binding model alongside LOCK_SINGLE_PROJECT
    assert "Home Anchor" in content
    assert "LOCK_SINGLE_PROJECT" in content


def test_path_ln_01_env_templates_optional_assistant_hub_examples():
    """Scenario [PATH-LN-01]: .env.example and environments/example.env expose commented optional home-based ASSISTANT_HUB_ROOT and EXCHANGE_DIR examples."""
    for rel_path in (".env.example", "environments/example.env"):
        template_path = ROOT_DIR / rel_path
        assert template_path.is_file(), f"{rel_path} must exist"
        content = template_path.read_text(encoding="utf-8")

        hub_commented = any(
            line.strip().startswith("#") and "ASSISTANT_HUB_ROOT=" in line and "~/" in line
            for line in content.splitlines()
        )
        exchange_commented = any(
            line.strip().startswith("#") and "EXCHANGE_DIR=" in line and "~/" in line
            for line in content.splitlines()
        )
        assert hub_commented, (
            f"{rel_path} must include commented home-based ASSISTANT_HUB_ROOT example (e.g. # ASSISTANT_HUB_ROOT=\"~/my-assistants\")"
        )
        assert exchange_commented, (
            f"{rel_path} must include commented home-based EXCHANGE_DIR example (e.g. # EXCHANGE_DIR=\"~/my-assistants/exchange\")"
        )


def test_err_path_ln_01_env_templates_commented_defaults_and_no_srv():
    """Scenario [ERR-PATH-LN-01]: Parsing .env.example and environments/example.env via dotenv_values confirms ASSISTANT_HUB_ROOT and EXCHANGE_DIR are inactive and /srv/agy-workspaces is absent."""
    from dotenv import dotenv_values

    for rel_path in (".env.example", "environments/example.env"):
        template_path = ROOT_DIR / rel_path
        assert template_path.is_file(), f"{rel_path} must exist"

        raw_text = template_path.read_text(encoding="utf-8")
        assert "/srv/agy-workspaces" not in raw_text, (
            f"{rel_path} must not contain /srv/agy-workspaces in active or commented lines"
        )

        parsed = dotenv_values(template_path)
        assert "ASSISTANT_HUB_ROOT" not in parsed, (
            f"{rel_path} must keep ASSISTANT_HUB_ROOT commented by default"
        )
        assert "EXCHANGE_DIR" not in parsed, (
            f"{rel_path} must keep EXCHANGE_DIR commented by default"
        )


def test_readme_assistant_config_and_terminology_err_doc_ln_01():
    """Scenarios [DOC-LN-01] and [ERR-DOC-LN-01]: README documents ASSISTANT_HUB_ROOT/EXCHANGE_DIR and preserves canonical CONTEXT.md vocabulary."""
    import re

    readme_file = ROOT_DIR / "README.md"
    assert readme_file.exists(), "README.md must exist"
    content = readme_file.read_text(encoding="utf-8")

    # 1. Configuration Reference (.env) table documents ASSISTANT_HUB_ROOT and EXCHANGE_DIR
    assert "### Configuration Reference (`.env`)" in content
    config_section = content.split("### Configuration Reference (`.env`)")[1].split("\n---\n")[0]
    rows = re.findall(r"\|\s*`([A-Z0-9_]+)`\s*\|\s*([^|]+)\|\s*([^|]+)\|", config_section)
    table_vars = {var: (default.strip(), desc.strip()) for var, default, desc in rows}

    assert "ASSISTANT_HUB_ROOT" in table_vars, (
        "README.md Configuration Reference table must document ASSISTANT_HUB_ROOT"
    )
    assert "EXCHANGE_DIR" in table_vars, (
        "README.md Configuration Reference table must document EXCHANGE_DIR"
    )

    hub_default, hub_desc = table_vars["ASSISTANT_HUB_ROOT"]
    assert "shared/USER.md" in hub_default or "shared/USER.md" in hub_desc, (
        "ASSISTANT_HUB_ROOT entry must mention shared/USER.md auto-detection"
    )
    exchange_default, exchange_desc = table_vars["EXCHANGE_DIR"]
    assert "sibling" in exchange_default.lower() or "sibling" in exchange_desc.lower(), (
        "EXCHANGE_DIR entry must mention bounded sibling auto-discovery"
    )

    # 2. [ERR-DOC-LN-01] Zero forbidden CONTEXT.md synonyms
    content_lower = content.lower()
    forbidden_synonyms = [
        "no project",
        "scratch",
        "conversations",
        "conversation context",
        "conversation trajectory",
        "conversation history",
        "multi-workspace",
        "target project repository",
    ]
    for term in forbidden_synonyms:
        assert term not in content_lower, (
            f"README.md must not contain forbidden CONTEXT.md synonym: {term!r}"
        )

    # 3. Zero implicit /srv auto-detection claims
    assert not re.search(r"auto-detect[^\n]*/srv", content, re.IGNORECASE)
    assert not re.search(r"implicitly[^\n]*/srv", content, re.IGNORECASE)
    assert not re.search(r"/srv/agy-workspaces[^\n]*auto-detect", content, re.IGNORECASE)









