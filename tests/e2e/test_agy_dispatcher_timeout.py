"""e2e (HATS-1598)

flow:   an agy tool call whose PreToolUse hook hangs instead of answering
cmds:
    sh -c '... "$AI_HATS_PYTHON" -m ai_hats.surfaces.agy.hook_dispatcher "$@"' sh PreToolUse Edit
expect: the hook is killed at its budget and the dispatcher exits 0 with a JSON
        deny verdict naming the hook and AI_HATS_HOOK_TIMEOUT_S (plus stderr),
        because agy 1.5.13 discards stdout on non-zero exit
why:    the dispatcher runs on EVERY tool call, so an unbounded hook wedges the
        whole session — one typo in a gate script and no tool ever returns
"""

from __future__ import annotations

from _helpers.sessions import stand_in_session

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ai_hats.surfaces.agy.global_hook import DISPATCHER_COMMAND

pytestmark = [pytest.mark.integration, pytest.mark.guards, pytest.mark.surfaces]

SESSION_ID = "e2e-sid-timeout"
BUDGET_S = 2.0


@pytest.fixture
def hanging_hook(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    """A session whose PreToolUse hook never returns; yields (project, env)."""
    project = tmp_path / "project"
    project.mkdir()
    cache = tmp_path / "cache"
    cache.mkdir()

    hook = tmp_path / "hangs.sh"
    hook.write_text("#!/bin/sh\nsleep 300\n")
    hook.chmod(0o755)
    (cache / "hooks.json").write_text(
        json.dumps({"PreToolUse": [{"matcher": "Edit", "command": str(hook)}]})
    )

    env = {
        **os.environ,
        "AI_HATS_SESSION_CACHE_DIR": str(cache),
        "AI_HATS_PYTHON": sys.executable,
        "AI_HATS_AGY_HOOK_TIMEOUT_S": str(BUDGET_S),
    }
    # HATS-1594: a session is its envelope; the bare id reads as an older build.
    stand_in_session(env, project, SESSION_ID)
    return project, env


def test_hanging_hook_is_killed_and_reported_broke(hanging_hook) -> None:
    """Without a bound this call never returns — pytest's own timeout is what
    ends the test, which is exactly what an agent's tool call experiences.

    On agy 1.5.13 the dispatcher exits 0 and reports the broken hook as a JSON
    deny naming the hook and AI_HATS_HOOK_TIMEOUT_S, because agy discards stdout
    on non-zero exit. The stderr assertion keeps this test honest too.
    """
    project, env = hanging_hook

    started = time.monotonic()
    proc = subprocess.run(
        ["sh", "-c", DISPATCHER_COMMAND, "sh", "PreToolUse", "Edit"],
        cwd=str(project),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    elapsed = time.monotonic() - started

    assert proc.returncode == 0, (
        f"agy 1.5.13 discards stdout on non-zero exit; got {proc.returncode}; "
        f"stderr:\n{proc.stderr[-300:]}"
    )
    spoken = json.loads(proc.stdout)
    assert spoken["decision"] == "deny", proc.stdout
    assert "timed out" in spoken["reason"] and "hangs.sh" in spoken["reason"], proc.stdout
    assert "AI_HATS_HOOK_TIMEOUT_S" in spoken["reason"], proc.stdout
    assert "timed out" in proc.stderr and "hangs.sh" in proc.stderr, (
        f"a killed hook must name itself and the budget: {proc.stderr[-300:]}"
    )
    assert elapsed < 30.0, (
        f"returned after {elapsed:.1f}s on a {BUDGET_S:g}s budget — the bound is "
        f"not the one the session asked for"
    )


def test_prompt_hook_still_runs_to_completion(hanging_hook) -> None:
    """The bound must not clip hooks that answer — the regression that would
    make a timeout look 'fixed' by refusing everything."""
    project, env = hanging_hook
    cache = Path(env["AI_HATS_SESSION_CACHE_DIR"])
    marker = cache.parent / "fired.txt"
    quick = cache.parent / "quick.sh"
    quick.write_text(f"#!/bin/sh\necho FIRED > '{marker}'\n")
    quick.chmod(0o755)
    (cache / "hooks.json").write_text(
        json.dumps({"PreToolUse": [{"matcher": "Edit", "command": str(quick)}]})
    )

    proc = subprocess.run(
        ["sh", "-c", DISPATCHER_COMMAND, "sh", "PreToolUse", "Edit"],
        cwd=str(project),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert proc.returncode == 0, f"a fast hook was refused: {proc.stderr[-300:]}"
    assert marker.is_file(), f"hook never fired; stderr:\n{proc.stderr[-300:]}"
