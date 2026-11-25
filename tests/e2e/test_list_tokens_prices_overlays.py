"""e2e (HATS-2004)

flow:   a project shapes a shipped role through a flat library override under
        `libraries/overrides/` and asks what that role costs
cmds:
    ai-hats self init -p claude -r assistant
    ai-hats list tokens assistant --approx
expect: the table carries the trait the override added (its prompt and its
        skill) and the override's own extra prompt, with an Always-on footer
why:    `list tokens` used to walk only the role's declared tree, missing
        project overrides while show-prompt composed them
"""
# comment-length: allow — the four-field catalog block, schema in gen_e2e_catalog.py

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.library]

OVERLAY_TRAIT = "dev::go-grpc"  # not in assistant's declared tree
OVERLAY_TRAIT_SKILL = "golang-grpc"
OVERLAY_SENTINEL = "## ZZ OVERLAY SENTINEL"


def _run(cmd, *, cwd, env, timeout):
    result = subprocess.run(
        [str(c) for c in cmd],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    assert result.returncode == 0, f"{cmd}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    return result


def test_list_tokens_prices_the_overlaid_role(shared_launcher, tmp_path: Path):
    launcher, base_env, _venv = shared_launcher
    env = {**base_env, "COLUMNS": "220"}  # keep the table from wrapping names
    env.pop("PYTHONPATH", None)

    proj = tmp_path / "proj"
    proj.mkdir()
    _run(
        [launcher, "self", "init", "-p", "claude", "-r", "assistant"],
        cwd=proj,
        env=env,
        timeout=120,
    )

    local_lib = proj / "libraries"
    (local_lib / "extra").mkdir(parents=True)
    (local_lib / "extra" / "prompt.md").write_text(
        f"---\nschema_version: 1\ntype: prompt\nblock: body\n---\n{OVERLAY_SENTINEL}\n"
    )
    (local_lib / "overrides").mkdir(parents=True)
    (local_lib / "overrides" / "assistant.yaml").write_text(
        f"schema_version: 1\ntype: override\napply: '^assistant$'\n"
        f"expr: '+ {OVERLAY_TRAIT} + extra::prompt'\n"
    )

    tokens = _run(
        [launcher, "list", "tokens", "assistant", "--approx"], cwd=proj, env=env, timeout=60
    )
    out = tokens.stdout
    assert OVERLAY_TRAIT in out, f"the override-added trait's prompt is not priced:\n{out}"
    assert OVERLAY_TRAIT_SKILL in out, f"the override-added trait's skill is not priced:\n{out}"
    assert "extra" in out and "prompt" in out and "injection" not in out, (
        f"the override's own extra prompt is not priced with flat category:\n{out}"
    )
    assert "Always-on" in out, f"no always-on figure to quote:\n{out}"


def test_list_tokens_rejects_removed_trait_flag(shared_launcher, tmp_path: Path):
    launcher, base_env, _venv = shared_launcher
    env = {**base_env, "COLUMNS": "220"}
    env.pop("PYTHONPATH", None)

    proj = tmp_path / "proj"
    proj.mkdir()
    _run(
        [launcher, "self", "init", "-p", "claude", "-r", "assistant"],
        cwd=proj,
        env=env,
        timeout=120,
    )

    result = subprocess.run(
        [str(launcher), "list", "tokens", "assistant", "--trait", "--approx"],
        cwd=str(proj),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode != 0, f"removed --trait flag was accepted:\n{result.stdout}"
    assert "--trait" in result.stderr
