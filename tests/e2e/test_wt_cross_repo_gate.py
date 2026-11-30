"""e2e (HATS-2200)

flow:   an ai-hats session edits a sibling repository from that repository's main checkout
cmds:   Edit <foreign-main>/settings.yaml
expect: the composed PreToolUse chain denies the edit and names the foreign wt recipe
why:    every repository must follow the same worktree policy; session cwd must not exempt main

flow:   an agent rewinds a branch in a sibling repository
cmds:   git -C <foreign-main> reset --hard HEAD~1
expect: wt_git_gate denies on main and permits the same operation in a linked worktree
why:    file edits and destructive git state changes need one cross-repository policy
"""

from __future__ import annotations

import subprocess as sp

import pytest

from _helpers.git import git, init_repo
from _helpers.hook_chain import (
    build_session_settings,
    pretooluse_hooks,
    run_chain,
    run_tool_chain,
)

pytestmark = [pytest.mark.integration, pytest.mark.guards, pytest.mark.wt]

# HATS-2200: both hook kinds classify the target repository, not the session repository.
MARKER = "GUARDRAIL (worktree-isolation)"


@pytest.fixture(scope="module")
def chain(shared_launcher, tmp_path_factory):
    launcher, base_env, _venv = shared_launcher
    env = dict(base_env)
    env.pop("PYTHONPATH", None)
    env["HOME"] = str(tmp_path_factory.mktemp("wt-cross-home"))

    project = tmp_path_factory.mktemp("wt-cross-project")
    init_repo(project)
    res = sp.run(  # noqa: S603 - launcher path from the session fixture
        [str(launcher), "self", "init", "-p", "claude", "-r", "dev-python", "--no-wizard"],
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=180,
    )
    assert res.returncode == 0, f"self init failed:\n{res.stdout}\n{res.stderr}"

    foreign = tmp_path_factory.mktemp("wt-cross-foreign")
    init_repo(foreign)
    linked = tmp_path_factory.mktemp("wt-cross-linked") / "linked"
    git(foreign, "worktree", "add", "-b", "task/hats-2200", str(linked))
    return project, foreign, linked, build_session_settings(project), env


def test_foreign_main_config_edit_is_denied_by_wt_gate(chain):
    project, foreign, _linked, settings, env = chain
    assert any("wt_gate.py" in hook for hook in pretooluse_hooks(settings, "Edit"))

    verdict = run_tool_chain(
        project,
        "Edit",
        {"file_path": str(foreign / "settings.yaml"), "old_string": "a", "new_string": "b"},
        settings=settings,
        env=env,
        cwd=project,
    )

    assert verdict.hook == "wt_gate.py", verdict
    assert verdict.denied, verdict
    assert MARKER in verdict.reason, verdict.reason
    assert f"cd {foreign} && ai-hats wt create task/hats-NNN" in verdict.reason, verdict.reason


@pytest.mark.parametrize("relative", ["library/prompt.md", "libraries/skills/probe/SKILL.md"])
def test_foreign_main_library_markdown_is_denied(chain, relative):
    project, foreign, _linked, settings, env = chain

    verdict = run_tool_chain(
        project,
        "Write",
        {"file_path": str(foreign / relative), "content": "change\n"},
        settings=settings,
        env=env,
        cwd=project,
    )

    assert verdict.hook == "wt_gate.py", verdict
    assert verdict.denied, verdict
    assert MARKER in verdict.reason, verdict.reason


def test_foreign_linked_worktree_edit_is_allowed(chain):
    project, _foreign, linked, settings, env = chain

    verdict = run_tool_chain(
        project,
        "Edit",
        {"file_path": str(linked / "settings.yaml"), "old_string": "a", "new_string": "b"},
        settings=settings,
        env=env,
        cwd=project,
    )

    assert not verdict.gated, verdict


def test_foreign_main_git_reset_is_denied_by_wt_git_gate(chain):
    project, foreign, _linked, settings, env = chain
    assert any("wt_git_gate.py" in hook for hook in pretooluse_hooks(settings, "Bash"))

    verdict = run_chain(
        project,
        f"git -C {foreign} reset --hard HEAD~1",
        settings=settings,
        env=env,
        cwd=project,
    )

    assert verdict.hook == "wt_git_gate.py", verdict
    assert verdict.denied, verdict
    assert MARKER in verdict.reason, verdict.reason


def test_foreign_linked_worktree_git_reset_is_allowed(chain):
    project, _foreign, linked, settings, env = chain

    verdict = run_chain(
        project,
        f"git -C {linked} reset --hard HEAD~1",
        settings=settings,
        env=env,
        cwd=project,
    )

    assert not verdict.gated, verdict
