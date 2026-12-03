"""e2e (HATS-1952)

flow:   an agent runs multiline Bash commands across the composed PreToolUse chain
cmds:
    cd <project> && ai-hats wt merge task/hats-1
    cd <project>
    ai-hats wt merge task/hats-1
    cd <project>
    rack transition HATS-1 done
    echo hi
    rm -rf volumes/
    echo hi
    AI_HATS_FUTURE_GATE_ACK=1 make done-gate
    echo hi
    git reset --hard HEAD~1
    cat <<'EOF' > /tmp/note.md
    ai-hats wt merge
    EOF
expect: multiline commands get the same ask/deny verdicts and consent tickets as
        their `&&` equivalents, `cd <worktree>` after a newline avoids false
        `wt_git_gate` denials, and non-shell heredoc data does not false-positive
why:    three hook parsers split with shlex(whitespace_split=True), which treated
        newlines as spaces and left every Bash guard blind from line 2 onward
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from _helpers.env import checkout_pythonpath
from _helpers.git import git, init_repo
from _helpers.hook_chain import (
    approved_command,
    build_session_settings,
    pretooluse_hooks,
    run_chain,
)
from _helpers.sessions import stand_in_wrapped_session

pytestmark = [pytest.mark.integration, pytest.mark.guards, pytest.mark.consent]

REPO_ROOT = Path(__file__).resolve().parents[2]
TICKET_ENV = "AI_HATS_CONSENT_TICKET"


@pytest.fixture(scope="module")
def chain(tmp_path_factory, checkout_bin: Path):
    """A real composed project with a linked worktree and a consent-carrying session."""
    from ai_hats.assembler import Assembler
    from ai_hats.models import ProjectConfig

    base = tmp_path_factory.mktemp("multiline-chain")
    root = base / "proj"
    root.mkdir()
    init_repo(root, branch="master")
    (root / "tracked.txt").write_text("one\n", encoding="utf-8")
    git(root, "add", "tracked.txt")
    git(root, "commit", "-m", "second commit", "--no-verify")

    lib = base / "library"
    shutil.copytree(
        REPO_ROOT / "packages/ai-hats-library/src/ai_hats_library",
        lib,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    layers = [str(lib / layer) for layer in ("core", "usage")]
    ProjectConfig(provider="claude", library_paths=layers).save(root / "ai-hats.yaml")
    Assembler(root).init()

    settings = build_session_settings(root)
    worktree = base / "wt-linked"
    git(root, "worktree", "add", "-q", "-b", "task/hats-1952-probe", str(worktree))

    env = os.environ.copy()
    for name in [k for k in env if k.startswith("AI_HATS_") and k.endswith("ACK")]:
        del env[name]
    env.pop(TICKET_ENV, None)
    env["PYTHONPATH"] = checkout_pythonpath(REPO_ROOT, env.get("PYTHONPATH", ""))
    env["PATH"] = os.pathsep.join([str(checkout_bin), env.get("PATH", "")])
    env["AI_HATS_USER_HOME"] = str(base / "user-home")
    env["AI_HATS_ROOT_PID"] = str(os.getpid())
    env = stand_in_wrapped_session(env, root, "e2e-multiline-chain")
    return root.resolve(), worktree.resolve(), settings, env


def test_the_composed_chain_wires_all_bash_guards_and_shared_parser(chain):
    """Positive control: silence below is a verdict, never a missing hook or helper."""
    _project, _worktree, settings, _env = chain
    hooks = pretooluse_hooks(settings, "Bash")
    names = {h.rsplit("/", 1)[-1].strip() for h in hooks}
    assert {
        "safety_gate.py",
        "ack_prefix_guard.py",
        "wt_git_gate.py",
        "pre_bash_task_merge_guard.sh",
    }.issubset(names), f"missing expected Bash guards: {names}"
    assert (settings.parent / "hooks" / "_lib" / "shell_walk.py").is_file()


def test_multiline_wt_merge_matches_and_list_verdict(chain):
    """HATS-1952: `cd <dir>\\nai-hats wt merge` must raise the same ask + ticket as `&&`."""
    project, _worktree, settings, env = chain
    and_verdict = run_chain(
        project, f"cd {project} && ai-hats wt merge task/hats-1", settings=settings, env=env
    )
    nl_verdict = run_chain(
        project, f"cd {project}\nai-hats wt merge task/hats-1", settings=settings, env=env
    )

    assert and_verdict.decision == "ask", and_verdict
    assert nl_verdict.decision == "ask", nl_verdict
    rewritten = approved_command(nl_verdict)
    assert rewritten.startswith(f"cd {project}\n{TICKET_ENV}="), rewritten
    assert rewritten.endswith(" ai-hats wt merge task/hats-1"), rewritten


def test_multiline_rack_done_matches_and_list_verdict(chain):
    project, _worktree, settings, env = chain
    and_verdict = run_chain(
        project, f"cd {project} && rack transition HATS-1 done", settings=settings, env=env
    )
    nl_verdict = run_chain(
        project, f"cd {project}\nrack transition HATS-1 done", settings=settings, env=env
    )

    assert and_verdict.decision == "ask", and_verdict
    assert nl_verdict.decision == "ask", nl_verdict
    rewritten = approved_command(nl_verdict)
    assert rewritten.startswith(f"cd {project}\n{TICKET_ENV}="), rewritten
    assert rewritten.endswith(" rack transition HATS-1 done"), rewritten


@pytest.mark.parametrize(
    ("label", "command"),
    [
        ("destructive rm after newline", "echo hi\nrm -rf volumes/"),
        ("shell heredoc destructive rm", "bash <<'EOF'\nrm -rf volumes/\nEOF"),
        (
            "ack prefix self-grant after newline",
            "echo hi\nAI_HATS_FUTURE_GATE_ACK=1 make done-gate",
        ),
        ("git reset --hard in main after newline", "echo hello\ngit reset --hard HEAD~1"),
    ],
)
def test_multiline_does_not_bypass_any_deny_guard(chain, label, command):
    project, _worktree, settings, env = chain
    verdict = run_chain(project, command, settings=settings, env=env, cwd=project)
    assert verdict.denied, f"{label} was not denied: {verdict}"


def test_multiline_task_merge_into_main_is_denied(chain):
    project, worktree, settings, env = chain
    verdict = run_chain(
        project,
        f"cd {project}\ngit merge task/hats-1",
        settings=settings,
        env=env,
        cwd=worktree,
    )
    assert verdict.denied, f"expected deny on multiline raw task merge: {verdict}"


def test_inl_087_multiline_cd_to_worktree_avoids_false_main_checkout_deny(chain):
    """INL-087: `lsof ... || echo ...` before a newline must not swallow the
    next line's `cd <worktree>` and falsely blame the MAIN checkout."""
    project, worktree, settings, env = chain
    verdict = run_chain(
        project,
        f"lsof -i :8000 || echo none\ncd {worktree} && git reset --hard HEAD~1",
        settings=settings,
        env=env,
        cwd=project,
    )
    assert not verdict.gated, f"false refusal on worktree reset after newline cd: {verdict}"


def test_non_shell_heredoc_data_does_not_false_positive(chain):
    project, _worktree, settings, env = chain
    cmd = (
        "cat <<'EOF' > /tmp/note.md\n"
        "don't run ai-hats wt merge\n"
        "rm -rf volumes/\n"
        "rack transition HATS-1 done\n"
        "AI_HATS_FUTURE_GATE_ACK=1 make done-gate\n"
        "git reset --hard HEAD~1\n"
        "EOF"
    )
    verdict = run_chain(project, cmd, settings=settings, env=env, cwd=project)
    assert not verdict.gated, f"heredoc data triggered a false verdict: {verdict}"
