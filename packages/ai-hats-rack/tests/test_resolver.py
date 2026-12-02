"""Walk-up root resolver: pure resolution, typed refusal, zero mkdir (HATS-1021)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ai_hats_rack.resolver import (
    DEFAULT_PREFIX,
    ForeignProjectPinError,
    NoProjectRootError,
    find_project_root,
    load_root,
    resolve_root,
)

SRC = Path(__file__).resolve().parent.parent / "src" / "ai_hats_rack"


def _snapshot(root: Path) -> list[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def test_walk_up_finds_agent_dir_from_nested_subdir(tmp_path):
    (tmp_path / ".agent" / "ai-hats").mkdir(parents=True)
    nested = tmp_path / "a" / "b" / "c"
    nested.mkdir(parents=True)
    assert find_project_root(nested) == tmp_path


def test_walk_up_finds_ai_hats_yaml_marker(tmp_path):
    (tmp_path / "ai-hats.yaml").write_text("task_prefix: XX\n")
    nested = tmp_path / "sub"
    nested.mkdir()
    assert find_project_root(nested) == tmp_path


def test_nearest_marker_wins(tmp_path):
    (tmp_path / ".agent" / "ai-hats").mkdir(parents=True)
    inner = tmp_path / "vendored"
    (inner / ".agent" / "ai-hats").mkdir(parents=True)
    assert find_project_root(inner / ".agent") == inner
    assert find_project_root(inner) == inner


def test_no_marker_returns_none(tmp_path):
    assert find_project_root(tmp_path / "nowhere") is None


def test_bare_dot_agent_without_ai_hats_is_not_a_marker(tmp_path):
    (tmp_path / ".agent").mkdir()
    child = tmp_path / "dev" / "app"
    child.mkdir(parents=True)
    assert find_project_root(child) is None


def test_walk_up_stops_at_git_dir_boundary(tmp_path):
    (tmp_path / ".agent" / "ai-hats").mkdir(parents=True)
    repo = tmp_path / "dev" / "fresh-repo"
    (repo / ".git").mkdir(parents=True)
    sub = repo / "src"
    sub.mkdir()
    assert find_project_root(sub) is None


def test_walk_up_finds_onboarded_repo_root_carrying_git_dir(tmp_path):
    repo = tmp_path / "proj"
    (repo / ".git").mkdir(parents=True)
    (repo / "ai-hats.yaml").write_text("task_prefix: PRJ\n")
    sub = repo / "src"
    sub.mkdir()
    assert find_project_root(sub) == repo


def test_load_root_reads_config(tmp_path):
    (tmp_path / "ai-hats.yaml").write_text("ai_hats_dir: .hats\ntask_prefix: SBX\n")
    root = load_root(tmp_path)
    assert root.tasks_dir == tmp_path / ".hats" / "tracker" / "backlog" / "tasks"
    assert root.prefix == "SBX"


def test_load_root_defaults_without_config(tmp_path):
    root = load_root(tmp_path)
    assert root.tasks_dir == tmp_path / ".agent" / "ai-hats" / "tracker" / "backlog" / "tasks"
    assert root.prefix == DEFAULT_PREFIX


def test_load_root_tolerates_malformed_config(tmp_path):
    (tmp_path / "ai-hats.yaml").write_text("- not\n- a\n- mapping\n")
    root = load_root(tmp_path)
    assert root.prefix == DEFAULT_PREFIX


def test_explicit_override_passes_through(tmp_path):
    override = tmp_path / "elsewhere" / "tasks"
    root = resolve_root(tmp_path, override)
    assert root.tasks_dir == override
    assert root.prefix == DEFAULT_PREFIX


# ----- HATS-1038 C2: gitlink hop + override project_dir anchor ----------------


def _make_linked_worktree(tmp_path):
    """Build the git-worktree metadata layout by hand (no real git): a main
    checkout with ``.agent/`` and a linked worktree whose ``.git`` is a gitlink
    file pointing at ``main/.git/worktrees/<name>`` (with a ``commondir``)."""
    main = tmp_path / "main"
    (main / ".agent" / "ai-hats").mkdir(parents=True)
    wt_meta = main / ".git" / "worktrees" / "wt1"
    wt_meta.mkdir(parents=True)
    (wt_meta / "commondir").write_text("../..\n")  # → main/.git
    wt = tmp_path / "wt1"
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {wt_meta}\n")
    return main, wt


def test_gitlink_hop_resolves_main_root_from_worktree(tmp_path):
    main, wt = _make_linked_worktree(tmp_path)
    assert find_project_root(wt) == main
    nested = wt / "src" / "pkg"
    nested.mkdir(parents=True)
    assert find_project_root(nested) == main


def test_gitlink_hop_beats_stray_marker_in_worktree(tmp_path):
    # The worktree carries its own ai-hats.yaml (the K6 sandbox shape) — the hop
    # must still win, or transitions from the worktree mis-anchor to it.
    main, wt = _make_linked_worktree(tmp_path)
    (wt / "ai-hats.yaml").write_text("task_prefix: STRAY\n")
    assert find_project_root(wt) == main


def test_main_checkout_is_not_hopped(tmp_path):
    # A ``.git`` directory (not a gitlink file) means the main repo — no hop.
    main = tmp_path / "main"
    (main / ".agent" / "ai-hats").mkdir(parents=True)
    (main / ".git").mkdir()
    assert find_project_root(main) == main


def test_override_anchors_project_dir_at_real_root(tmp_path):
    (tmp_path / "ai-hats.yaml").write_text("task_prefix: SBX\n")
    sub = tmp_path / "packages" / "x"
    sub.mkdir(parents=True)
    override = tmp_path / "custom" / "tasks"
    root = resolve_root(sub, override)
    assert root.tasks_dir == override
    assert root.project_dir == tmp_path  # gap #3: not `sub`
    # The ANCHOR is this project; the backlog is not. A catalog outside the
    # project's tracker is not one of the backlogs it declares, so nothing owns
    # it and its ids are not stamped with this project's prefix (HATS-1573,
    # ruling 2026-08-12).
    assert root.backlog_owner is None
    assert root.prefix == DEFAULT_PREFIX


# ----- HATS-1573: the anchor and the backlog's owner are two different roles --


def test_without_an_override_the_owner_is_the_anchor(tmp_path):
    # They agree by construction: load_root derives tasks_dir FROM project_dir.
    main, wt = _make_linked_worktree(tmp_path)
    root = resolve_root(wt)
    assert root.project_dir == main
    assert root.backlog_owner == main


def test_an_explicit_override_names_the_backlogs_own_project(tmp_path):
    main, wt = _make_linked_worktree(tmp_path)
    sandbox = tmp_path / "sbx"
    sandbox.mkdir()
    (sandbox / "ai-hats.yaml").write_text("task_prefix: SBX\n")
    override = sandbox / ".agent" / "ai-hats" / "tracker" / "backlog" / "tasks"
    root = resolve_root(wt, override)
    assert root.project_dir == main  # C2: the anchor still hops to the main checkout
    assert root.backlog_owner == sandbox  # the composition follows the backlog


def test_the_owner_walk_up_never_hops_the_gitlink(tmp_path):
    # The sharpest shape: one input, the two roles answer differently. The hop is
    # cwd semantics; applied to a backlog path it would hand the sandbox's gates
    # to the enclosing checkout — the HATS-1573 defect itself.
    main, wt = _make_linked_worktree(tmp_path)
    (wt / "ai-hats.yaml").write_text("task_prefix: STRAY\n")
    override = wt / "custom" / "tasks"
    root = resolve_root(wt, override)
    assert root.project_dir == main
    # Not the enclosing checkout, which is the whole point — and not the stray
    # marker beside it either: neither declares a tracker holding this catalog.
    assert root.backlog_owner is None


def test_an_anchorless_backlog_has_no_owner(tmp_path):
    # No marker above the scratch backlog: nothing owns it, and we do not guess
    # (HATS-197 / HATS-839 — a mis-resolved root is how stray trackers are born).
    main, wt = _make_linked_worktree(tmp_path)
    override = tmp_path / "scratch" / "tasks"
    root = resolve_root(wt, override)
    assert root.project_dir == main
    assert root.backlog_owner is None


def test_the_prefix_comes_from_the_backlogs_own_project(tmp_path):
    caller = tmp_path / "caller"
    (caller / ".agent").mkdir(parents=True)
    (caller / "ai-hats.yaml").write_text("task_prefix: CALLER\n")
    sandbox = tmp_path / "sbx"
    sandbox.mkdir()
    (sandbox / "ai-hats.yaml").write_text("task_prefix: SBX\n")
    override = sandbox / ".agent" / "ai-hats" / "tracker" / "backlog" / "tasks"
    assert resolve_root(caller, override).prefix == "SBX"


def test_an_anchorless_backlog_does_not_inherit_the_callers_prefix(tmp_path):
    # Ids in a throwaway backlog must not be stamped with the caller project's
    # prefix — the backlog is not that project's, and nothing owns it.
    caller = tmp_path / "caller"
    (caller / ".agent").mkdir(parents=True)
    (caller / "ai-hats.yaml").write_text("task_prefix: CALLER\n")
    root = resolve_root(caller, tmp_path / "scratch" / "tasks")
    assert root.backlog_owner is None
    assert root.prefix == DEFAULT_PREFIX


def test_a_relative_override_is_resolved_against_the_caller(tmp_path):
    """The answer must not depend on whatever cwd a later reader has: a bare
    walk-up over a relative path answered ``.``, and that ``.`` then travelled to
    a gate as ``AI_HATS_PROJECT_DIR``."""
    caller = tmp_path / "caller"
    (caller / ".agent").mkdir(parents=True)
    sandbox = caller / "sbx"
    (sandbox / ".agent" / "ai-hats" / "tracker" / "backlog").mkdir(parents=True)
    (sandbox / "ai-hats.yaml").write_text("task_prefix: SBX\n")
    relative = Path("sbx/.agent/ai-hats/tracker/backlog/tasks")

    root = resolve_root(caller, relative)

    assert root.tasks_dir == caller / relative
    assert root.backlog_owner == sandbox
    assert root.prefix == "SBX"


def test_a_leaked_ai_hats_dir_takes_the_prefix_of_the_backlog_it_names(tmp_path):
    """Same rule as the override road: ids name the backlog's project. The env
    road kept the caller's prefix, stamping it onto another project's cards."""
    caller = tmp_path / "caller"
    (caller / ".agent").mkdir(parents=True)
    (caller / "ai-hats.yaml").write_text("task_prefix: CALLER\n")
    other = tmp_path / "other"
    (other / ".agent" / "ai-hats").mkdir(parents=True)
    (other / "ai-hats.yaml").write_text("task_prefix: OTHER\n")

    root = resolve_root(caller, None, environ={"AI_HATS_DIR": str(other / ".agent" / "ai-hats")})

    assert root.backlog_owner == other
    assert root.prefix == "OTHER"


def test_a_project_owns_the_backlogs_under_its_tracker_and_no_others(tmp_path):
    """Ownership is containment, not proximity (ruling 2026-08-12).

    The measured shape: a scratch backlog anywhere under a home directory that
    happens to carry a tracker became that home's property — its role composed
    gates onto a backlog it never declared, and the transition rewrote its
    STATE.md. Both catalogs below sit under the same marker; only one is the
    project's own.
    """
    project = tmp_path / "home"
    tracker = project / ".agent" / "ai-hats" / "tracker"
    (tracker / "backlog" / "tasks").mkdir(parents=True)
    (project / "ai-hats.yaml").write_text("task_prefix: HOME\n")
    caller = project / "checkout"
    (caller / ".agent").mkdir(parents=True)

    own = resolve_root(caller, tracker / "backlog" / "tasks")
    sibling = resolve_root(caller, tracker / "hypotheses")
    scratch = resolve_root(caller, project / "scratch" / "tasks")

    assert own.backlog_owner == project
    assert sibling.backlog_owner == project  # a sibling catalog IS the project's
    assert scratch.backlog_owner is None  # merely underneath it is not
    assert scratch.prefix == DEFAULT_PREFIX


def test_foreign_root_is_typed_error_and_never_mkdirs(tmp_path):
    # HATS-839: a start with no project marker must NOT bootstrap a phantom
    # tracker — typed refusal, filesystem byte-identical before and after.
    stray = tmp_path / "just" / "some" / "dir"
    stray.mkdir(parents=True)
    before = _snapshot(tmp_path)
    with pytest.raises(NoProjectRootError) as err:
        resolve_root(stray)
    assert _snapshot(tmp_path) == before
    assert "--tasks-dir" in str(err.value)  # the refusal names the escape hatch


def test_resolution_of_valid_root_is_pure_too(tmp_path):
    (tmp_path / ".agent" / "ai-hats").mkdir(parents=True)
    before = _snapshot(tmp_path)
    resolve_root(tmp_path / ".agent")
    assert _snapshot(tmp_path) == before


def test_resolver_and_docstore_never_read_cwd():
    # caller_cwd is threaded through from the CLI entry (HATS-840 discipline).
    import ast

    for module in ("resolver.py", "docstore.py"):
        tree = ast.parse((SRC / module).read_text(encoding="utf-8"))
        offenders = [
            node.attr
            for node in ast.walk(tree)
            if isinstance(node, ast.Attribute) and node.attr in ("cwd", "getcwd")
        ]
        assert not offenders, f"{module} reads the process cwd: {offenders}"


def test_env_moves_tasks_dir(tmp_path):
    (tmp_path / ".agent" / "ai-hats").mkdir(parents=True)
    sbx = tmp_path / "sbx"
    env = {"AI_HATS_DIR": str(sbx)}
    root = resolve_root(tmp_path, environ=env)
    assert root.tasks_dir == sbx / "tracker" / "backlog" / "tasks"
    assert root.project_dir == tmp_path


def test_explicit_override_beats_env(tmp_path):
    (tmp_path / ".agent" / "ai-hats").mkdir(parents=True)
    sbx = tmp_path / "sbx"
    override = tmp_path / "custom" / "tasks"
    env = {"AI_HATS_DIR": str(sbx)}
    root = resolve_root(tmp_path, tasks_dir_override=override, environ=env)
    assert root.tasks_dir == override


def test_env_not_consulted_when_environ_omitted(tmp_path):
    (tmp_path / ".agent" / "ai-hats").mkdir(parents=True)
    root = resolve_root(tmp_path)
    assert root.tasks_dir == tmp_path / ".agent" / "ai-hats" / "tracker" / "backlog" / "tasks"


def test_matching_pin_honored(tmp_path):
    (tmp_path / ".agent" / "ai-hats").mkdir(parents=True)
    sbx = tmp_path / "sbx"
    env = {
        "AI_HATS_DIR": str(sbx),
        "AI_HATS_PROJECT_DIR": str(tmp_path),
    }
    root = resolve_root(tmp_path, environ=env)
    assert root.tasks_dir == sbx / "tracker" / "backlog" / "tasks"


def test_foreign_pin_raises_and_creates_nothing(tmp_path):
    main = tmp_path / "main"
    main.mkdir()
    (main / ".agent" / "ai-hats").mkdir(parents=True)
    other = tmp_path / "other"
    other.mkdir()
    sbx = tmp_path / "sbx"
    env = {
        "AI_HATS_DIR": str(sbx),
        "AI_HATS_PROJECT_DIR": str(other),
    }
    before = _snapshot(tmp_path)
    with pytest.raises(ForeignProjectPinError) as exc_info:
        resolve_root(main, environ=env)
    assert _snapshot(tmp_path) == before
    err_str = str(exc_info.value)
    assert str(other) in err_str
    assert str(main) in err_str
    assert "--tasks-dir" in err_str


def test_empty_env_value_is_unset(tmp_path):
    (tmp_path / ".agent" / "ai-hats").mkdir(parents=True)
    env = {"AI_HATS_DIR": ""}
    root = resolve_root(tmp_path, environ=env)
    assert root.tasks_dir == tmp_path / ".agent" / "ai-hats" / "tracker" / "backlog" / "tasks"


def test_env_consulted_when_cwd_has_no_project_marker(tmp_path):
    bare_cwd = tmp_path / "bare"
    bare_cwd.mkdir()
    sbx = tmp_path / "sbx"
    env = {"AI_HATS_DIR": str(sbx)}
    root = resolve_root(bare_cwd, environ=env)
    assert root.project_dir == bare_cwd
    assert root.tasks_dir == sbx / "tracker" / "backlog" / "tasks"


def test_pin_alone_is_noop(tmp_path):
    (tmp_path / ".agent" / "ai-hats").mkdir(parents=True)
    env = {"AI_HATS_PROJECT_DIR": "/some/foreign/path"}
    root = resolve_root(tmp_path, environ=env)
    assert root.tasks_dir == tmp_path / ".agent" / "ai-hats" / "tracker" / "backlog" / "tasks"


def test_env_expands_user(tmp_path):
    (tmp_path / ".agent" / "ai-hats").mkdir(parents=True)
    env = {"AI_HATS_DIR": "~/sbx"}
    root = resolve_root(tmp_path, environ=env)
    assert root.tasks_dir == Path("~/sbx").expanduser() / "tracker" / "backlog" / "tasks"


def test_env_resolution_creates_nothing(tmp_path):
    (tmp_path / ".agent" / "ai-hats").mkdir(parents=True)
    sbx = tmp_path / "sbx"
    env = {"AI_HATS_DIR": str(sbx)}
    before = _snapshot(tmp_path)
    resolve_root(tmp_path, environ=env)
    assert _snapshot(tmp_path) == before
