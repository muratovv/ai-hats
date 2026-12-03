"""e2e (HATS-2101)

flow:   a developer lists surface capabilities and previews a grok session
        with and without `+ surfaces::grok` / `+ surfaces::grok::bundled-skills`
cmds:
    ai-hats list capabilities
    ai-hats -p grok -r assistant --dry-run --materialize --dry-run-json
    ai-hats -p grok -r "assistant + surfaces::grok" --dry-run --materialize --dry-run-json
    ai-hats -p claude -r "assistant + surfaces::grok" --dry-run-json
expect: list capabilities prints surfaces::grok::bundled-skills; default grok
        config.toml ignores <session_home>/bundled/skills while keeping
        <session_home>/skills active; + surfaces::grok omits bundled/skills;
        claude silently ignores the foreign grok capability
why:    grok bundled platform skills are hidden by default and opted into via
        the flat DSL capability mechanism across CLI, library, and surface
"""
# comment-length: allow — the four-field catalog block, schema in gen_e2e_catalog.py

from __future__ import annotations

import json
import subprocess
import tomllib
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.surfaces]


def _run(cmd, *, cwd: Path, env: dict[str, str], timeout: int = 120) -> subprocess.CompletedProcess:
    result = subprocess.run(
        [str(c) for c in cmd],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    assert result.returncode == 0, f"{cmd}\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    return result


def test_e2e_list_capabilities_and_grok_bundled_skills_toggle(shared_launcher, tmp_path: Path):
    launcher, base_env, _venv = shared_launcher
    grok_home = tmp_path / "grok_home"
    grok_home.mkdir()
    env = {
        **base_env,
        "COLUMNS": "220",
        "GROK_HOME": str(grok_home),
    }
    env.pop("PYTHONPATH", None)

    proj = tmp_path / "proj"
    proj.mkdir()
    _run([launcher, "self", "init", "-p", "grok", "-r", "assistant"], cwd=proj, env=env)

    listed = _run([launcher, "list", "capabilities"], cwd=proj, env=env)
    assert "surfaces::grok::bundled-skills" in listed.stdout
    assert "grok" in listed.stdout
    assert "bundled_skills" in listed.stdout

    def _config_path(record: dict) -> Path:
        return Path(
            next(
                entry["target"]
                for entry in record["materialized"]
                if entry["target"].endswith("/grok-home/config.toml")
            )
        )

    default_res = _run(
        [launcher, "-p", "grok", "-r", "assistant", "--dry-run", "--materialize", "--dry-run-json"],
        cwd=proj,
        env=env,
    )
    default_record = json.loads(default_res.stdout)
    assert default_record["composition"]["capabilities"] == []
    default_cfg_path = _config_path(default_record)
    session_home = default_cfg_path.parent
    default_cfg = tomllib.loads(default_cfg_path.read_text(encoding="utf-8"))
    assert str(session_home / "bundled" / "skills") in default_cfg["skills"]["ignore"]
    assert str(session_home / "skills") not in default_cfg["skills"]["ignore"]

    enabled_res = _run(
        [
            launcher,
            "-p",
            "grok",
            "-r",
            "assistant + surfaces::grok",
            "--dry-run",
            "--materialize",
            "--dry-run-json",
        ],
        cwd=proj,
        env=env,
    )
    enabled_record = json.loads(enabled_res.stdout)
    assert enabled_record["composition"]["capabilities"] == [
        {"name": "surfaces::grok::bundled-skills", "surface": "grok", "key": "bundled_skills"}
    ]
    enabled_cfg = tomllib.loads(_config_path(enabled_record).read_text(encoding="utf-8"))
    assert str(session_home / "bundled" / "skills") not in enabled_cfg["skills"]["ignore"]
    assert str(session_home / "skills") not in enabled_cfg["skills"]["ignore"]

    claude_res = _run(
        [launcher, "-p", "claude", "-r", "assistant + surfaces::grok", "--dry-run-json"],
        cwd=proj,
        env=env,
    )
    claude_record = json.loads(claude_res.stdout)
    assert claude_record["composition"]["capabilities"] == [
        {"name": "surfaces::grok::bundled-skills", "surface": "grok", "key": "bundled_skills"}
    ]
