"""e2e (HATS-2139)

flow:   a supervisor answering a native Kimi approval for plan -> execute
cmds:
    PreToolUse -> PermissionResult -> rack transition SBX-<id> execute
expect: the real rack moves the real card once after approval; reject, missing
        result, and replay leave its persisted state untouched
why:    the composed role, hook chain and command middleware must share one
        one-shot approval even though Kimi ignores updatedInput
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from _helpers.env import checkout_pythonpath
from _helpers.git import git as _git
from _helpers.sessions import stand_in_wrapped_session
from ai_hats_core.layout import ProjectLayout

pytestmark = [pytest.mark.integration, pytest.mark.consent]

REPO_ROOT = Path(__file__).resolve().parents[2]
SESSION_ID = "e2e-kimi-native"
TASKS_SUB = Path(".agent") / "ai-hats" / "tracker" / "backlog" / "tasks"
PLAN_SECTIONS = (
    "\n## Requirements\nx\n## Approach & counter\nx\n"
    "## Scope & Out-of-scope\nx\n## Steps\n1. x\n## Verification Protocol\nx\n"
)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    _git(root, "init", "-b", "master")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "Test")
    (root / "ai-hats.yaml").write_text("task_prefix: SBX\n", encoding="utf-8")
    (root / ".gitignore").write_text(".agent/\nai-hats.yaml\n", encoding="utf-8")
    (root / TASKS_SUB).mkdir(parents=True)
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "init")
    return root


@pytest.fixture
def session(project: Path, tmp_path: Path, checkout_bin: Path):
    env = os.environ.copy()
    for name in [key for key in env if key.startswith("AI_HATS_") and key.endswith("ACK")]:
        env.pop(name)
    env.pop("AI_HATS_CONSENT_TICKET", None)
    env["PYTHONPATH"] = checkout_pythonpath(REPO_ROOT, env.get("PYTHONPATH", ""))
    env["PATH"] = os.pathsep.join([str(checkout_bin), env.get("PATH", "")])
    env["KIMI_CODE_HOME"] = str(tmp_path / "kimi-home")
    env["AI_HATS_ROOT_PID"] = str(os.getpid())
    env["AI_HATS_DIR"] = str(project / ".agent" / "ai-hats")
    env = stand_in_wrapped_session(env, project, SESSION_ID, provider="kimi")
    env["AI_HATS_RUN_MODE"] = "hitl"
    env["AI_HATS_PYTHON"] = sys.executable
    cache = ProjectLayout.at(project).cache.session(SESSION_ID)
    env["AI_HATS_SESSION_CACHE_DIR"] = str(cache)
    return project, env, cache


@pytest.fixture
def planned(project: Path, session):
    _, env, _ = session

    def _make() -> str:
        created = _rack(project, env, "create", "native consent", "--role", "assistant")
        assert created.returncode == 0, created.stdout + created.stderr
        task_id = next(word for word in created.stdout.split() if word.startswith("SBX-"))
        moved = _rack(project, env, "transition", task_id, "plan")
        assert moved.returncode == 0, moved.stdout + moved.stderr
        plan_md = project / TASKS_SUB / task_id / "plan.md"
        plan_md.write_text(plan_md.read_text(encoding="utf-8") + PLAN_SECTIONS, encoding="utf-8")
        return task_id

    return _make


def _rack(project: Path, env: dict, *args: str):
    return subprocess.run(  # noqa: S603,S607 — real rack through the session wrapper
        ["rack", *args],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _state_of(project: Path, env: dict, task_id: str) -> str:
    seen = _rack(project, env, "context", task_id, "--json")
    assert seen.returncode == 0, seen.stdout + seen.stderr
    return json.loads(seen.stdout)["task"]["state"]


def _shim(cache: Path, event: str, payload: dict, env: dict, cwd: Path):
    return subprocess.run(  # noqa: S603 — materialized session hook
        [str(cache / "hooks" / event)],
        input=json.dumps(payload),
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _pre_payload(project: Path, command: str) -> dict:
    return {
        "hook_event_name": "PreToolUse",
        "session_id": "kimi-native-session",
        "tool_call_id": "tool-native-1",
        "cwd": str(project),
        "tool_name": "Bash",
        "tool_input": repr({"command": command}),
    }


def _result_payload(pre: dict, command: str, decision: str) -> dict:
    return {
        **pre,
        "hook_event_name": "PermissionResult",
        "tool_input": {"command": command},
        "decision": decision,
    }


def _run_original(project: Path, env: dict, command: str):
    return subprocess.run(  # noqa: S603 — exact command under test
        ["bash", "-c", command],  # noqa: S607 — resolved through session PATH
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_approved_native_consent_runs_original_command_once(session, planned) -> None:
    project, env, cache = session
    task_id = planned()
    command = f"rack transition {task_id} execute"
    pre = _pre_payload(project, command)
    asked = _shim(cache, "PreToolUse", pre, env, project)

    assert asked.returncode == 0, asked.stderr
    spoken = json.loads(asked.stdout)["hookSpecificOutput"]
    assert spoken["permissionDecision"] == "ask"
    assert "updatedInput" not in spoken
    assert _state_of(project, env, task_id) == "plan"

    answered = _shim(
        cache, "PermissionResult", _result_payload(pre, command, "approved"), env, project
    )
    assert answered.returncode == 0, answered.stderr
    ran = _run_original(project, env, command)

    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert _state_of(project, env, task_id) == "execute"

    assert _rack(project, env, "transition", task_id, "blocked").returncode == 0
    assert _rack(project, env, "transition", task_id, "plan").returncode == 0
    replayed = _run_original(project, env, command)

    assert replayed.returncode != 0
    assert "requires supervisor approval" in replayed.stdout + replayed.stderr
    assert _state_of(project, env, task_id) == "plan"


@pytest.mark.parametrize("decision", [None, "rejected"], ids=["no-result", "reject"])
def test_unapproved_native_consent_never_moves_the_card(session, planned, decision) -> None:
    project, env, cache = session
    task_id = planned()
    command = f"rack transition {task_id} execute"
    pre = _pre_payload(project, command)
    asked = _shim(cache, "PreToolUse", pre, env, project)
    assert asked.returncode == 0, asked.stderr
    if decision is not None:
        answered = _shim(
            cache, "PermissionResult", _result_payload(pre, command, decision), env, project
        )
        assert answered.returncode == 0, answered.stderr

    refused = _run_original(project, env, command)

    assert refused.returncode != 0
    assert "requires supervisor approval" in refused.stdout + refused.stderr
    assert _state_of(project, env, task_id) == "plan"


def test_native_consent_covers_the_real_review_to_done_transition(session, planned) -> None:
    project, env, cache = session
    task_id = planned()
    setup_env = {**env, "AI_HATS_CONSENT_ACK": "1"}
    for state in ("execute", "document", "review"):
        moved = _rack(project, setup_env, "transition", task_id, state)
        assert moved.returncode == 0, moved.stdout + moved.stderr

    command = f"rack transition {task_id} done"
    pre = _pre_payload(project, command)
    asked = _shim(cache, "PreToolUse", pre, env, project)
    assert asked.returncode == 0, asked.stderr
    assert _state_of(project, env, task_id) == "review"

    answered = _shim(
        cache,
        "PermissionResult",
        _result_payload(pre, command, "approved"),
        env,
        project,
    )
    assert answered.returncode == 0, answered.stderr
    ran = _run_original(project, env, command)

    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert _state_of(project, env, task_id) == "done"


def test_native_consent_runs_the_real_worktree_merge(session) -> None:
    from _helpers.git import branches, log_subjects, worktrees

    project, env, cache = session
    branch = "task/native-merge"
    created = _run_original(project, env, f"ai-hats wt create {branch}")
    assert created.returncode == 0, created.stdout + created.stderr
    worktree = worktrees(project)[branch]
    (worktree / "native.txt").write_text("native\n", encoding="utf-8")
    _git(worktree, "add", "-A")
    _git(worktree, "commit", "-m", "native work")

    command = f"ai-hats wt merge {branch}"
    pre = _pre_payload(project, command)
    asked = _shim(cache, "PreToolUse", pre, env, project)
    assert asked.returncode == 0, asked.stderr
    assert branch in branches(project)
    assert "native work" not in log_subjects(project)

    answered = _shim(
        cache,
        "PermissionResult",
        _result_payload(pre, command, "approved"),
        env,
        project,
    )
    assert answered.returncode == 0, answered.stderr
    ran = _run_original(project, env, command)

    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert branch not in branches(project)
    assert "native work" in log_subjects(project)


def test_native_consent_runs_the_real_worktree_discard(session) -> None:
    from _helpers.git import branches, worktrees

    project, env, cache = session
    branch = "task/native-discard"
    created = _run_original(project, env, f"ai-hats wt create {branch}")
    assert created.returncode == 0, created.stdout + created.stderr
    assert branch in worktrees(project)

    command = f"ai-hats wt discard {branch}"
    pre = _pre_payload(project, command)
    asked = _shim(cache, "PreToolUse", pre, env, project)
    assert asked.returncode == 0, asked.stderr
    assert branch in worktrees(project)

    answered = _shim(
        cache,
        "PermissionResult",
        _result_payload(pre, command, "approved"),
        env,
        project,
    )
    assert answered.returncode == 0, answered.stderr
    ran = _run_original(project, env, command)

    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert branch not in worktrees(project)
    assert branch not in branches(project)


def test_hook_only_removal_uses_a_plain_native_ask_without_a_ticket(session) -> None:
    project, env, cache = session
    command = f"rm -rf {project}"
    asked = _shim(cache, "PreToolUse", _pre_payload(project, command), env, project)

    assert asked.returncode == 0, asked.stderr
    spoken = json.loads(asked.stdout)["hookSpecificOutput"]
    assert spoken["permissionDecision"] == "ask"
    assert "updatedInput" not in spoken
    assert not (project / ".git" / "ai-hats" / "consent").exists()
    assert project.is_dir()
