import pytest
from unittest.mock import patch, AsyncMock
from src.workspace_hook import run_workspace_triage


@pytest.mark.asyncio
async def test_workspace_hook_nonexistent_workspace():
    res = await run_workspace_triage("/non/existent/path", "test prompt")
    assert res is None


@pytest.mark.asyncio
async def test_workspace_hook_workspace_without_helper(tmp_path):
    res = await run_workspace_triage(tmp_path, "test prompt")
    assert res is None


@pytest.mark.asyncio
async def test_workspace_hook_tele_space_mock(tmp_path):
    # Tests bridge execution with mock subprocess
    helper_dir = tmp_path / "scripts"
    helper_dir.mkdir(parents=True)
    helper_file = helper_dir / "typesafe_judgement_helper.py"
    helper_file.write_text("# dummy")

    mock_proc = AsyncMock()
    mock_proc.returncode = 0
    mock_proc.communicate = AsyncMock(return_value=(
        b'{"status": "success", "data": {"intent": "code_execution", "primary_specialist": "cody"}}',
        b""
    ))

    with patch("asyncio.create_subprocess_exec", return_value=mock_proc):
        res = await run_workspace_triage(tmp_path, "Cody tolong bikinin skrip backup")
        assert res is not None
        assert res.get("intent") == "code_execution"
        assert res.get("primary_specialist") == "cody"
