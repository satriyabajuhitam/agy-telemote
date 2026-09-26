"""
Workspace Capability Hook (`src/workspace_hook.py`)
Decoupled bridge that probes the active workspace for optional capabilities
such as TypeSafe intelligent triage, without creating dependency coupling.
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Optional, Dict, Any


logger = logging.getLogger("agy_telemote.workspace_hook")


def _find_workspace_python(workspace_dir: Path) -> Path:
    """Detects the virtual environment Python interpreter within the target workspace."""
    candidates = [
        workspace_dir / "venv/bin/python",
        workspace_dir / ".venv/bin/python",
        workspace_dir / "env/bin/python",
    ]
    for c in candidates:
        if c.is_file() and os_access_executable(c):
            return c
    return Path(sys.executable)


def os_access_executable(path: Path) -> bool:
    import os
    return os.access(path, os.X_OK)


async def run_workspace_triage(
    workspace_dir: str | Path,
    prompt: str,
    timeout: float = 3.0,
) -> Optional[Dict[str, Any]]:
    """
    Executes the workspace's TypeSafe triage helper if present, returning
    structured intent metadata or None if absent, failing, or timed out.
    """
    if not workspace_dir or not prompt or not prompt.strip():
        return None

    ws_path = Path(workspace_dir).resolve()
    if not ws_path.is_dir():
        return None

    script_path = ws_path / "scripts/typesafe_judgement_helper.py"
    if not script_path.is_file():
        # Clean exit: workspace does not implement TypeSafe helper
        return None

    python_bin = _find_workspace_python(ws_path)
    cmd = [
        str(python_bin),
        str(script_path),
        "--triage",
        prompt.strip()[:1000],  # Bound prompt length
        "--format",
        "json",
        "--timeout",
        str(timeout),
    ]

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(ws_path),
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout + 0.8)
        except asyncio.TimeoutError:
            try:
                proc.kill()
                await proc.wait()
            except Exception:
                pass
            logger.debug("Workspace triage timed out after %.1fs", timeout)
            return None

        if proc.returncode == 0 and stdout:
            raw_text = stdout.decode("utf-8", errors="replace").strip()
            # In case of any stdout logging before json, look for the json block
            json_start = raw_text.find("{")
            if json_start != -1:
                data = json.loads(raw_text[json_start:])
                if data.get("status") == "success":
                    return data.get("data")

        logger.debug("Workspace triage exited with code %s: %s", proc.returncode, stderr.decode("utf-8", errors="replace") if stderr else "")
        return None
    except Exception as exc:
        logger.debug("Workspace triage execution error: %s", exc)
        return None
