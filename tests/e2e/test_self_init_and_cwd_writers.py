"""e2e (HATS-2210)

flow:   real host launcher + real `python -m ai_hats` subprocesses exercising:
        1) `ai-hats self init` in a fresh child git repo beneath a parent carrying
           bare `.agent/` (the INL-087/$HOME bug) AND beneath an onboarded parent;
        2) repo-mutating CLI commands (`config set`, `self update --check`) run
           from project B while `AI_HATS_SESSION_IDENTITY` / `AI_HATS_PROJECT_DIR`
           / `AI_HATS_DIR` point at project A.
cmds:
    <launcher> self init -p claude -r assistant --no-wizard
    <python> -m ai_hats config set --task-prefix PROJB
    <launcher> self update --check
expect: `self init` initializes ONLY cwd and leaves parent untouched; cwd-scoped
        writers target project B and leave project A untouched.
why:    verifies the real bash-launcher + Python CLI subprocess boundary where
        unit mocks cannot observe env-pin and walk-up interactions.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml

from _helpers.git import git
from ai_hats.paths import PROJECT_CONFIG
from ai_hats.session_identity import SessionIdentity

pytestmark = [pytest.mark.integration, pytest.mark.install]


def _init_git_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    git(path, "init", "-b", "master")
    git(path, "config", "user.email", "test@example.com")
    git(path, "config", "user.name", "Test")


def test_self_init_stays_in_cwd_despite_parent_dot_agent_and_onboarded_parent(
    shared_launcher, tmp_path: Path
) -> None:
    """Reproduces HATS-2210 end-to-end: neither a foreign parent/.agent/ nor an
    onboarded parent dir can hijack `ai-hats self init` out of cwd."""
    launcher, base_env, _venv = shared_launcher
    env = dict(base_env)
    env.pop("PYTHONPATH", None)
    for k in (
        "AI_HATS_PROJECT_DIR",
        "AI_HATS_DIR",
        "AI_HATS_SESSION_IDENTITY",
        "AI_HATS_SESSION_ID",
        "AI_HATS_ROLE",
    ):
        env.pop(k, None)

    # Case 1: stray bare ~/.agent (non-ai-hats tool dir) in parent.
    fake_home = tmp_path / "home"
    (fake_home / ".agent").mkdir(parents=True)
    child_a = fake_home / "dev" / "airproxy"
    _init_git_repo(child_a)

    res_a = subprocess.run(  # noqa: S603 — fixed argv, launcher under test
        [str(launcher), "self", "init", "-p", "claude", "-r", "assistant", "--no-wizard"],
        cwd=str(child_a),
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    out_a = res_a.stdout + res_a.stderr
    assert res_a.returncode == 0, f"self init failed in child_a:\n{out_a}"
    assert (child_a / PROJECT_CONFIG).is_file(), f"child_a not initialized:\n{out_a}"
    assert (child_a / ".agent" / "ai-hats").is_dir(), f"child_a namespace missing:\n{out_a}"
    assert not (fake_home / PROJECT_CONFIG).exists(), f"parent leaked ai-hats.yaml:\n{out_a}"
    assert not (fake_home / ".agent" / "ai-hats").exists(), (
        f"parent leaked .agent/ai-hats:\n{out_a}"
    )

    # Case 2: genuinely onboarded parent above a fresh non-git child dir.
    onboarded_parent = tmp_path / "onboarded-parent"
    (onboarded_parent / ".agent" / "ai-hats").mkdir(parents=True)
    (onboarded_parent / PROJECT_CONFIG).write_text(
        "schema_version: 5\nai_hats_dir: .agent/ai-hats\nprovider: claude\ntask_prefix: PAR\n"
    )
    parent_before = (onboarded_parent / PROJECT_CONFIG).read_text()
    child_b = onboarded_parent / "nested-new-app"
    child_b.mkdir()

    res_b = subprocess.run(  # noqa: S603 — fixed argv, launcher under test
        [str(launcher), "self", "init", "-p", "claude", "-r", "assistant", "--no-wizard"],
        cwd=str(child_b),
        env=env,
        capture_output=True,
        text=True,
        timeout=300,
    )
    out_b = res_b.stdout + res_b.stderr
    assert res_b.returncode == 0, f"self init failed in child_b:\n{out_b}"
    assert (child_b / PROJECT_CONFIG).is_file(), f"child_b not initialized:\n{out_b}"
    assert (onboarded_parent / PROJECT_CONFIG).read_text() == parent_before


def test_cwd_writers_ignore_foreign_session_envelope(shared_launcher, tmp_path: Path) -> None:
    """Direct `python -m ai_hats config set` and `launcher self update --check`
    standing in project B under a live session for project A target project B."""
    launcher, base_env, venv = shared_launcher
    python_exe = venv / "bin" / "python"

    project_a = tmp_path / "project-a"
    project_b = tmp_path / "project-b"
    for proj, prefix in ((project_a, "PROJA"), (project_b, "PROJB")):
        (proj / ".agent" / "ai-hats").mkdir(parents=True)
        (proj / PROJECT_CONFIG).write_text(
            f"schema_version: 5\nai_hats_dir: .agent/ai-hats\n"
            f"provider: claude\ntask_prefix: {prefix}\n"
        )

    session_env = dict(base_env)
    session_env.pop("PYTHONPATH", None)
    session_env["AI_HATS_PROJECT_DIR"] = str(project_a.resolve())
    session_env["AI_HATS_DIR"] = str((project_a / ".agent" / "ai-hats").resolve())
    session_env.update(
        SessionIdentity(
            id="sess-a",
            role="assistant",
            provider="claude",
            project_dir=project_a.resolve(),
            session_dir=(project_a / ".agent" / "ai-hats" / "sessions" / "sess-a").resolve(),
        ).to_env()
    )

    # Direct python invocation (no launcher scrubbing): `config set` still targets B!
    res_set = subprocess.run(  # noqa: S603 — fixed argv, venv python under test
        [str(python_exe), "-m", "ai_hats", "config", "set", "--task-prefix", "NEWB"],
        cwd=str(project_b),
        env=session_env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    out_set = res_set.stdout + res_set.stderr
    assert res_set.returncode == 0, f"config set failed:\n{out_set}"
    cfg_a = yaml.safe_load((project_a / PROJECT_CONFIG).read_text())
    cfg_b = yaml.safe_load((project_b / PROJECT_CONFIG).read_text())
    assert cfg_a["task_prefix"] == "PROJA", f"session project A was mutated:\n{out_set}"
    assert cfg_b["task_prefix"] == "NEWB", f"cwd project B was not updated:\n{out_set}"

    # Host launcher `self update --check` under the same foreign session targets B,
    # even if AI_HATS_PROJECT_DIR was stripped leaving only AI_HATS_SESSION_IDENTITY.
    bare_envelope_env = dict(session_env)
    bare_envelope_env.pop("AI_HATS_PROJECT_DIR", None)
    bare_envelope_env.pop("AI_HATS_DIR", None)
    res_upd = subprocess.run(  # noqa: S603 — fixed argv, launcher under test
        [str(launcher), "self", "update", "--check"],
        cwd=str(project_b),
        env=bare_envelope_env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert "session envelope is pinned to project" in res_upd.stderr, (
        f"launcher did not drop bare foreign envelope:\nstderr:\n{res_upd.stderr}"
    )
    assert str(project_b.resolve()) in res_upd.stderr or "Layer triage" in res_upd.stdout
