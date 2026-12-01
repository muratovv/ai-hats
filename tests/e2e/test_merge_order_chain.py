"""e2e (HATS-2062, HATS-2201)

flow:   an agent driving a card through the review road and merging its branch,
        including companion worktrees whose card lives in a registered root
cmds:   rack transition HATS-001 execute → ai-hats wt merge task/hats-001  # refused
        rack transition HATS-001 review  (branch pre-merged)               # refused
        ai-hats wt merge task/hats-001   (card in review)                  # lands
expect: wt:pre-merge refuses the merge while the card is before the review
        road and names the state; ->review refuses a card whose branch is
        already merged into master; on the road (review) local and companion
        merges land, while a card absent from every root stays fail-closed
why:    the PreToolUse guard (test_task_merge_guard_chain.py) only keeps the
        agent on the managed path; the card-state invariant itself lives at
        wt:pre-merge and ->review, and only a real merge/transition exercises
        local and registered-root resolution, the check and refusal text together
"""  # comment-length: allow — the e2e catalog header format

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from _helpers.env import consented
from _helpers.git import git as _git
from _helpers.sessions import stand_in_wrapped_session

pytestmark = [pytest.mark.integration, pytest.mark.gates, pytest.mark.rack]

REPO_ROOT = Path(__file__).resolve().parents[2]
SESSION = "e2e-merge-order"
PLAN_FILL = (
    "\n## Requirements\n\nprobe\n\n## Scope & Out-of-scope\n\nprobe\n\n"
    "## Steps\n\nprobe\n\n## Verification Protocol\n\nprobe\n"
)


def _init_project(root: Path, layers: list[str], prefix: str = "TASK") -> Path:
    from ai_hats.assembler import Assembler
    from ai_hats.models import ProjectConfig

    from _helpers.git import init_repo

    root.mkdir()
    init_repo(root, branch="master")
    ProjectConfig(provider="claude", library_paths=layers, task_prefix=prefix).save(
        root / "ai-hats.yaml"
    )
    Assembler(root).init()
    return root


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A checkout on `master` whose library is seeded INTO the sandbox: a suite
    running from a linked worktree would otherwise hand check resolution a
    worktree-rooted library — refused by ADR-0019 D9 clause 4."""
    lib = tmp_path / "library"
    shutil.copytree(
        REPO_ROOT / "packages/ai-hats-library/src/ai_hats_library",
        lib,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    # A library ROOT holds roles/ skills/ … directly — the shipped layers are
    # the roots here, not the package dir that contains them.
    layers = [str(lib / layer) for layer in ("core", "usage")]
    return _init_project(tmp_path / "proj", layers)


@pytest.fixture
def library_layers(tmp_path: Path) -> list[str]:
    return [str(tmp_path / "library" / layer) for layer in ("core", "usage")]


@pytest.fixture
def env(project: Path, tmp_path: Path, checkout_bin: Path) -> dict:
    e = os.environ.copy()
    for name in [k for k in e if k.startswith("AI_HATS_")]:
        del e[name]
    e["AI_HATS_USER_HOME"] = str(tmp_path / "user-home")
    e["AI_HATS_ROOT_PID"] = str(os.getpid())
    e["PATH"] = os.pathsep.join(
        [str(checkout_bin), str(Path(sys.executable).parent), e.get("PATH", "")]
    )
    return stand_in_wrapped_session(e, project, SESSION)


def _run(env: dict, cwd: Path, *argv: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(argv), cwd=str(cwd), env=env, capture_output=True, text=True, timeout=180
    )


def _rack(env: dict, project: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return _run(env, project, "rack", *args)


def _card_id(project: Path, env: dict) -> str:
    created = _rack(env, project, "create", "merge-order probe")
    assert created.returncode == 0, created.stderr
    match = re.search(r"Created: (\S+)", created.stdout)
    assert match, created.stdout
    return match.group(1)


def _to_execute(project: Path, env: dict, card: str) -> None:
    assert _rack(env, project, "transition", card, "plan").returncode == 0
    plan_md = project / ".agent/ai-hats/tracker/backlog/tasks" / card / "plan.md"
    plan_md.write_text(plan_md.read_text(encoding="utf-8") + PLAN_FILL, encoding="utf-8")
    acked = {**consented(env), "AI_HATS_PLAN_ACK": "1"}
    moved = _rack(acked, project, "transition", card, "execute")
    assert moved.returncode == 0, moved.stdout + moved.stderr


def _worktree_of(project: Path, card: str) -> Path:
    listed = _git(project, "worktree", "list", "--porcelain").stdout
    want = f"refs/heads/task/{card.lower()}"
    path: str | None = None
    for line in listed.splitlines():
        if line.startswith("worktree "):
            path = line.partition(" ")[2]
        if line == f"branch {want}" and path is not None:
            return Path(path)
    raise AssertionError(f"no worktree for {card}:\n{listed}")


def _commit_in_worktree(project: Path, card: str) -> None:
    wt = _worktree_of(project, card)
    (wt / "work.txt").write_text("work\n", encoding="utf-8")
    _git(wt, "add", "work.txt")
    _git(wt, "commit", "-q", "-m", "work")


def _project_env(env: dict, project: Path) -> dict:
    direct = env.copy()
    for key in ("AI_HATS_SESSION_IDENTITY", "AI_HATS_SESSION_ID", "AI_HATS_SESSION_CACHE_DIR"):
        direct.pop(key, None)
    return stand_in_wrapped_session(direct, project, f"{SESSION}-{project.name}")


def _create_worktree_with_commit(project: Path, env: dict, card: str, note: str) -> Path:
    branch = f"task/{card.lower()}"
    created = _run(env, project, "ai-hats", "wt", "create", branch)
    assert created.returncode == 0, created.stdout + created.stderr
    wt = _worktree_of(project, card)
    (wt / f"{note}.txt").write_text(f"{note}\n", encoding="utf-8")
    _git(wt, "add", f"{note}.txt")
    _git(wt, "commit", "-q", "-m", note)
    return wt


def _assert_merge_cleaned_up(project: Path, card: str, wt: Path) -> None:
    branch = f"task/{card.lower()}"
    state = project / ".agent/ai-hats/sessions/worktrees" / f"task-{card.lower()}.json"
    assert not wt.exists()
    assert not _git(project, "branch", "--list", branch).stdout
    assert not state.exists()


def test_pre_merge_refuses_before_the_review_road(project: Path, env: dict) -> None:
    card = _card_id(project, env)
    _to_execute(project, env, card)
    _commit_in_worktree(project, card)

    refused = _run(consented(env), project, "ai-hats", "wt", "merge", f"task/{card.lower()}")

    assert refused.returncode != 0, f"the merge went through at execute:\n{refused}"
    assert "execute" in refused.stdout + refused.stderr
    assert "work" not in _git(project, "log", "--format=%s", "master").stdout


def test_review_edge_refuses_a_pre_merged_branch(project: Path, env: dict) -> None:
    card = _card_id(project, env)
    _to_execute(project, env, card)
    _commit_in_worktree(project, card)
    # The PROX-619 shape: the branch lands in master before the card enters review.
    _git(project, "merge", "-q", "--no-ff", f"task/{card.lower()}", "-m", "early merge")

    assert _rack(env, project, "transition", card, "document").returncode == 0
    refused = _rack(consented(env), project, "transition", card, "review")

    assert refused.returncode != 0, f"a blind card entered review:\n{refused}"
    assert "was already merged" in refused.stdout + refused.stderr


def test_the_review_road_merges(project: Path, env: dict) -> None:
    """Positive control: the sanctioned chain — execute → document → review →
    consented merge — lands the branch in master (HATS-2062)."""
    card = _card_id(project, env)
    _to_execute(project, env, card)
    _commit_in_worktree(project, card)
    assert _rack(env, project, "transition", card, "document").returncode == 0
    entered = _rack(consented(env), project, "transition", card, "review")
    assert entered.returncode == 0, entered.stdout + entered.stderr

    merged = _run(consented(env), project, "ai-hats", "wt", "merge", f"task/{card.lower()}")

    assert merged.returncode == 0, f"the on-road merge was refused:\n{merged}"
    assert "work" in _git(project, "log", "--format=%s", "master").stdout


def test_cross_project_review_road_merges_companion_worktrees(
    project: Path, env: dict, tmp_path: Path, library_layers: list[str]
) -> None:
    """HATS-2201: companion branches follow their card's registered root."""
    env = {**env, "RACK_ROOTS_FILE": str(tmp_path / "roots.yaml")}
    card = _card_id(project, env)
    registered = _rack(env, project, "root", "add", str(project))
    assert registered.returncode == 0, registered.stdout + registered.stderr
    _to_execute(project, env, card)
    _commit_in_worktree(project, card)

    without_rack = _init_project(tmp_path / "without-rack", library_layers, "EMPTY")
    with_dots_rack = _init_project(tmp_path / "with-dots-rack", library_layers, "DOTS")
    companions = [without_rack, with_dots_rack]
    companion_envs = {companion: _project_env(env, companion) for companion in companions}
    companion_wts = {}
    for index, companion in enumerate(companions):
        note = f"companion-{index}"
        companion_wts[companion] = _create_worktree_with_commit(
            companion, companion_envs[companion], card, note
        )

    dots_card = _card_id(with_dots_rack, companion_envs[with_dots_rack])
    dots_wt = _create_worktree_with_commit(
        with_dots_rack, companion_envs[with_dots_rack], dots_card, "dots-work"
    )

    for companion in companions:
        refused = _run(
            consented(companion_envs[companion]),
            companion,
            "ai-hats",
            "wt",
            "merge",
            f"task/{card.lower()}",
        )
        assert refused.returncode != 0, f"the companion merged at execute:\n{refused}"
        output = refused.stdout + refused.stderr
        assert card in output
        assert "execute" in output
        assert f"project '{project.name}'" in output
        assert "companion-" not in _git(companion, "log", "--format=%s", "master").stdout

    assert _rack(env, project, "transition", card, "document").returncode == 0
    entered = _rack(consented(env), project, "transition", card, "review")
    assert entered.returncode == 0, entered.stdout + entered.stderr

    for index, companion in enumerate(companions):
        merged = _run(
            consented(companion_envs[companion]),
            companion,
            "ai-hats",
            "wt",
            "merge",
            f"task/{card.lower()}",
        )
        assert merged.returncode == 0, f"the on-road companion merge was refused:\n{merged}"
        assert f"companion-{index}" in _git(companion, "log", "--format=%s", "master").stdout
        _assert_merge_cleaned_up(companion, card, companion_wts[companion])

    assert dots_wt.exists()
    assert _git(with_dots_rack, "branch", "--list", f"task/{dots_card.lower()}").stdout

    finished = _rack(consented(env), project, "transition", card, "done")
    assert finished.returncode == 0, finished.stdout + finished.stderr
    assert "work" in _git(project, "log", "--format=%s", "master").stdout

    bogus_wt = _create_worktree_with_commit(
        without_rack, companion_envs[without_rack], "NOPE-9999", "bogus"
    )
    refused = _run(
        consented(companion_envs[without_rack]),
        without_rack,
        "ai-hats",
        "wt",
        "merge",
        "task/nope-9999",
    )
    assert refused.returncode != 0
    assert "cannot read card NOPE-9999's state" in refused.stdout + refused.stderr
    assert bogus_wt.exists()
    assert "bogus" not in _git(without_rack, "log", "--format=%s", "master").stdout
