"""The session catalog: folded leaves, cloned into one tree, only for `-re`."""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

from ai_hats_core.layout import ProjectLayout

import dataclasses

import pytest

from ai_hats.env import ENV_LIBRARY_DIR
from ai_hats.fs_digest import dir_digest
from ai_hats.library_clone import place_tree
from ai_hats.materialization import WriteKind
from ai_hats.processing import Root, compose
from ai_hats.session_artifacts import RunMode, SessionPolicy
from ai_hats.session_plan import plan_session, probe_host
from ai_hats.surface_registry import get_surface
from ai_hats.surfaces import Host, Launch, MaterializationPlan, Surface, apply
from ai_hats.surfaces.claude.provider import ClaudeSurface
from ai_hats.surfaces.plan import CompositionPlan

_SKILL = """\
---
name: guard
description: a guard
ai_hats:
  schema_version: 1
  type: skill
---
# Guard
"""

_PROMPT = """\
---
schema_version: 1
type: prompt
block: body
---
hello
"""

_RUNTIME = """\
schema_version: 1
type: hook
kind: runtime
at: PreToolUse
matcher: Bash
run: ../../skills/guard/hooks/guard.py
"""

_CONSENT = """\
schema_version: 1
type: hook
kind: consent
operation: rack.transition
at: ->done
"""

_OPERATION = """\
schema_version: 1
type: operation
surface: rack
reader: rack_transition
binds_ticket: true
"""

_OTHER = """\
schema_version: 1
type: hook
kind: runtime
at: PreToolUse
matcher: Edit
run: ../../skills/guard/hooks/guard.py
"""

_ROLE = """\
schema_version: 1
type: composite
expr: skills::guard + note::prompt + hooks::runtime::gate + hooks::consent::rack.transition::done
"""


def _write(root: Path, rel: str, text: str) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _library(root: Path) -> Path:
    _write(root, "skills/guard/SKILL.md", _SKILL)
    script = _write(root, "skills/guard/hooks/guard.py", "print('guard')\n")
    script.chmod(0o755)
    _write(root, "note/prompt.md", _PROMPT)
    _write(root, "hooks/runtime/gate.yaml", _RUNTIME)
    _write(root, "hooks/consent/rack.transition/done.yaml", _CONSENT)
    _write(root, "ops/rack.transition.yaml", _OPERATION)
    _write(root, "hooks/other/other.yaml", _OTHER)
    _write(root, "role.yaml", _ROLE)
    return root


def _layout(tmp_path: Path) -> ProjectLayout:
    project = tmp_path / "proj"
    (project / ".agent" / "ai-hats").mkdir(parents=True, exist_ok=True)
    return ProjectLayout(root=project, base=project / ".agent" / "ai-hats")


def test_a_placed_tree_keeps_its_own_inode(tmp_path: Path):
    """A write on either side stays there. Darwin reports a clone; elsewhere a copy still isolates."""
    source = tmp_path / "lib"
    source.mkdir()
    (source / "a.txt").write_text("payload\n")
    target = tmp_path / "session" / "library"
    how = place_tree(source, target)
    placed = target / "a.txt"
    assert placed.read_text() == "payload\n"
    assert placed.stat().st_ino != (source / "a.txt").stat().st_ino
    placed.write_text("clone\n")
    assert (source / "a.txt").read_text() == "payload\n"
    (source / "a.txt").write_text("origin\n")
    assert placed.read_text() == "clone\n"
    if sys.platform == "darwin":
        assert how == "cloned"
    else:
        assert how in ("cloned", "copied")


def test_a_directory_symlink_to_an_ancestor_does_not_escape(tmp_path: Path):
    """A link to the tree being copied must not nest until the path limit, and
    must not leave a symlink the next write would follow into the library."""
    source = tmp_path / "lib"
    source.mkdir()
    (source / "a.txt").write_text("payload\n")
    sub = source / "sub"
    sub.mkdir()
    (sub / "up").symlink_to(source, target_is_directory=True)
    target = tmp_path / "session"
    place_tree(source, target)
    placed = target / "sub" / "up"
    assert placed.is_dir()
    assert not placed.is_symlink()
    assert (source / "a.txt").read_text() == "payload\n"
    assert not (placed / "sub" / "up" / "sub").exists()


def test_a_symlink_in_the_tree_is_materialized_as_a_regular_file(tmp_path: Path):
    """A link left in the catalog would write through into the library."""
    source = tmp_path / "lib" / "sub"
    source.mkdir(parents=True)
    original = source / "a.txt"
    original.write_text("payload\n")
    (source / "link.txt").symlink_to(original)
    place_tree(source.parent, tmp_path / "session")
    placed = tmp_path / "session" / "sub" / "link.txt"
    assert placed.is_file()
    assert not placed.is_symlink()
    assert placed.read_text() == "payload\n"
    placed.write_text("clone\n")
    assert original.read_text() == "payload\n"


def test_placing_again_keeps_an_unchanged_file_and_drops_a_removed_one(tmp_path: Path):
    """A second placement clones only what must be written again."""
    source = tmp_path / "lib"
    source.mkdir()
    (source / "kept.txt").write_text("same\n")
    (source / "changed.txt").write_text("v1\n")
    (source / "gone.txt").write_text("bye\n")
    target = tmp_path / "session"
    place_tree(source, target)
    kept = target / "kept.txt"
    os.utime(kept, (1_000_000_000, 1_000_000_000))
    (source / "changed.txt").write_text("v2\n")
    (source / "gone.txt").unlink()
    place_tree(source, target)
    assert kept.stat().st_mtime == 1_000_000_000
    assert kept.read_text() == "same\n"
    assert (target / "changed.txt").read_text() == "v2\n"
    assert not (target / "gone.txt").exists()


class _BareSurface(Surface):
    """A planner that writes nothing of its own."""

    @property
    def name(self) -> str:
        return "bare"

    def system_prompt_path(self, layout: ProjectLayout) -> None:
        return None

    def rules_dir(self, session_dir: Path) -> Path:
        return session_dir

    def build_system_prompt(self, result: object) -> str:
        return ""

    def get_cli_command(self, args: list[str] | None = None) -> list[str]:
        del args
        return ["bare"]

    def get_env(self, session_dir: Path, layout: ProjectLayout) -> dict[str, str]:
        del session_dir, layout
        return {}

    def plan(
        self,
        composition: CompositionPlan,
        *,
        run_mode: RunMode,
        policy: SessionPolicy,
        root: Path,
        layout: ProjectLayout,
        host: Host,
    ) -> MaterializationPlan:
        del layout, host
        return MaterializationPlan(
            composition=composition,
            prompt=composition.prompt,
            surface=self.name,
            run_mode=run_mode,
            policy=policy,
            root=root,
            entries=(),
            env={},
            launch=Launch(args=(), sdk_options=None),
        )


def test_the_base_planner_attaches_the_catalog(tmp_path: Path):
    """The catalog is attached by plan_session. A provider that never mentions it still publishes."""
    root = _library(tmp_path / "lib")
    layout = _layout(tmp_path)
    composition = compose("role", [Root(root)], layout=layout, diagnostics=[])
    session = tmp_path / "session"
    surface = _BareSurface()
    plan = plan_session(
        composition,
        surface,
        run_mode=RunMode.AUTOMATE,
        policy=SessionPolicy(hooks=False),
        root=session,
        layout=layout,
        host=_host(),
    )
    reference = dataclasses.replace(composition, dsl=None)
    plain = plan_session(
        reference,
        surface,
        run_mode=RunMode.AUTOMATE,
        policy=SessionPolicy(hooks=False),
        root=session,
        layout=layout,
        host=_host(),
    )

    assert plan.env[ENV_LIBRARY_DIR] == str(session / "library")
    assert any(entry.target == session / "library" / "skills" / "guard" for entry in plan.entries)
    assert ENV_LIBRARY_DIR not in plain.env
    assert plain.entries == ()


def test_a_re_session_publishes_the_folded_leaves(tmp_path: Path):
    """The catalog holds raw leaves. The hook script is not copied again beside its yaml."""
    root = _library(tmp_path / "lib")
    composition = compose("role", [Root(root)], layout=_layout(tmp_path), diagnostics=[])
    session = tmp_path / "session"
    plan = _session_plan(tmp_path, composition, session, hooks=False)
    catalog = session / "library"
    assert plan.env["AI_HATS_LIBRARY_DIR"] == str(catalog)
    assert "AI_HATS_SESSION_CACHE_DIR" not in plan.env
    trees = [entry for entry in plan.entries if entry.kind is WriteKind.COPY_TREE]
    mirror_trees = [entry for entry in trees if "plugin" in entry.target.parts]
    catalog_trees = [entry for entry in trees if entry.target.is_relative_to(catalog)]
    assert mirror_trees and all(not entry.clone for entry in mirror_trees)
    assert catalog_trees and all(entry.clone for entry in catalog_trees)
    apply(plan)
    assert (catalog / "skills" / "guard" / "SKILL.md").read_bytes() == (
        root / "skills" / "guard" / "SKILL.md"
    ).read_bytes()
    assert (catalog / "skills" / "guard" / "hooks" / "guard.py").read_bytes() == (
        root / "skills" / "guard" / "hooks" / "guard.py"
    ).read_bytes()
    runtime = catalog / "hooks" / "runtime" / "gate.yaml"
    assert runtime.read_bytes() == (root / "hooks" / "runtime" / "gate.yaml").read_bytes()
    assert (catalog / "hooks" / "consent" / "rack.transition" / "done.yaml").read_bytes() == (
        root / "hooks" / "consent" / "rack.transition" / "done.yaml"
    ).read_bytes()
    assert (catalog / "note" / "prompt.md").read_bytes() == (
        root / "note" / "prompt.md"
    ).read_bytes()
    # The included hook yaml is the sample an absence check has to be able to find.
    assert runtime.is_file()
    assert not (catalog / "role.yaml").exists()
    assert not (catalog / "hooks" / "other" / "other.yaml").exists()
    assert not (catalog / "ops").exists()
    assert not (catalog / "hooks" / "runtime" / "guard.py").exists()
    mirror = session / "plugin" / "skills" / "guard" / "SKILL.md"
    assert mirror.is_file()
    assert mirror.stat().st_ino != (catalog / "skills" / "guard" / "SKILL.md").stat().st_ino


def _host() -> Host:
    return Host(python=Path("/opt/py/bin/python3"), path="/usr/bin", commands={})


def _session_plan(tmp_path: Path, composition: CompositionPlan, session: Path, *, hooks: bool):
    return plan_session(
        composition,
        ClaudeSurface(),
        run_mode=RunMode.AUTOMATE,
        policy=SessionPolicy(hooks=hooks),
        root=session,
        layout=_layout(tmp_path),
        host=_host(),
    )


def test_a_reference_session_publishes_no_catalog(tmp_path: Path):
    """`-r` has neither the key nor a catalog entry. The `-re` plan is the sample that must be found."""
    root = _library(tmp_path / "lib")
    re_composition = compose("role", [Root(root)], layout=_layout(tmp_path), diagnostics=[])
    re_plan = _session_plan(tmp_path, re_composition, tmp_path / "re", hooks=False)
    sample = re_plan.root / "library" / "hooks" / "runtime" / "gate.yaml"
    assert re_plan.env[ENV_LIBRARY_DIR] == str(re_plan.root / "library")
    assert any(entry.target == sample and entry.clone for entry in re_plan.entries)
    reference = dataclasses.replace(re_composition, dsl=None, library=())
    r_plan = _session_plan(tmp_path, reference, tmp_path / "ref", hooks=False)
    assert ENV_LIBRARY_DIR not in r_plan.env
    assert not any(entry.clone for entry in r_plan.entries)
    assert all(
        entry.target != r_plan.root / "library" / "hooks" / "runtime" / "gate.yaml"
        for entry in r_plan.entries
    )


def test_an_empty_re_expression_publishes_an_empty_catalog(tmp_path: Path):
    root = _library(tmp_path / "lib")
    composition = compose(
        "skills::guard - skills::guard", [Root(root)], layout=_layout(tmp_path), diagnostics=[]
    )
    assert composition.library == ()
    session = tmp_path / "session"
    plan = _session_plan(tmp_path, composition, session, hooks=False)
    catalog = session / "library"
    assert plan.env[ENV_LIBRARY_DIR] == str(catalog)
    apply(plan)
    assert catalog.is_dir()
    assert list(catalog.rglob("*")) == []
    assert (root / "skills" / "guard" / "SKILL.md").is_file()


def test_applying_the_catalog_again_drops_a_file_removed_from_the_library(tmp_path: Path):
    root = _library(tmp_path / "lib")
    layout = _layout(tmp_path)
    session = tmp_path / "session"
    notes = _write(root, "skills/guard/notes.md", "a note\n")
    apply(
        _session_plan(
            tmp_path,
            compose("role", [Root(root)], layout=layout, diagnostics=[]),
            session,
            hooks=False,
        )
    )
    kept = session / "library" / "skills" / "guard" / "SKILL.md"
    os.utime(kept, (1_000_000_000, 1_000_000_000))
    notes.unlink()
    apply(
        _session_plan(
            tmp_path,
            compose("role", [Root(root)], layout=layout, diagnostics=[]),
            session,
            hooks=False,
        )
    )
    assert kept.stat().st_mtime == 1_000_000_000
    assert not (session / "library" / "skills" / "guard" / "notes.md").exists()


def test_a_symlink_in_a_published_skill_does_not_write_through(tmp_path: Path):
    root = _library(tmp_path / "lib")
    original = root / "skills" / "guard" / "hooks" / "guard.py"
    (root / "skills" / "guard" / "alias.py").symlink_to(original)
    session = tmp_path / "session"
    apply(
        _session_plan(
            tmp_path,
            compose("role", [Root(root)], layout=_layout(tmp_path), diagnostics=[]),
            session,
            hooks=False,
        )
    )
    placed = session / "library" / "skills" / "guard" / "alias.py"
    assert placed.is_file() and not placed.is_symlink()
    placed.write_text("clone\n")
    assert original.read_text() == "print('guard')\n"


@pytest.mark.parametrize("name", ("agy", "claude", "cline", "codex", "grok", "kimi", "opencode"))
@pytest.mark.parametrize("hooks", (False, True))
def test_every_surface_publishes_the_catalog_only_for_re(tmp_path: Path, name: str, hooks: bool):
    """The key is set with and without runtime hooks. A reference plan grows no catalog entry."""
    surface = get_surface(name)
    layout = ProjectLayout.at(tmp_path / "proj")
    root = _library(tmp_path / "lib")
    composition = compose("role", [Root(root)], layout=layout, diagnostics=[])
    host = probe_host(surface=surface, cwd=layout.root)
    session = tmp_path / name / ("hooks" if hooks else "plain")
    plan = plan_session(
        composition,
        surface,
        run_mode=RunMode.AUTOMATE,
        policy=SessionPolicy(hooks=hooks),
        root=session,
        layout=layout,
        host=host,
    )
    assert plan.env[ENV_LIBRARY_DIR] == str(session / "library")
    reference = dataclasses.replace(composition, dsl=None, library=())
    r_plan = plan_session(
        reference,
        surface,
        run_mode=RunMode.AUTOMATE,
        policy=SessionPolicy(hooks=hooks),
        root=tmp_path / name / "reference" / ("hooks" if hooks else "plain"),
        layout=layout,
        host=host,
    )
    assert ENV_LIBRARY_DIR not in r_plan.env
    assert not any(entry.clone for entry in r_plan.entries)


def test_folded_leaves_become_library_artifacts_and_the_composite_does_not(tmp_path: Path):
    """Skill directory, prompt file, hook files. The composite that brought them stays out."""
    root = _library(tmp_path / "lib")
    plan = compose("role", [Root(root)], layout=_layout(tmp_path), diagnostics=[])

    by_rel = {artifact.relpath: artifact for artifact in plan.library}
    skill = by_rel["skills/guard"]
    assert skill.directory
    assert skill.source == (root / "skills" / "guard").resolve()
    assert skill.content_digest == dir_digest(skill.source)

    prompt = by_rel["note/prompt.md"]
    assert not prompt.directory
    assert prompt.source == (root / "note" / "prompt.md").resolve()
    assert prompt.content_digest == hashlib.sha256(prompt.source.read_bytes()).hexdigest()

    runtime = by_rel["hooks/runtime/gate.yaml"]
    consent = by_rel["hooks/consent/rack.transition/done.yaml"]
    assert runtime.source.read_bytes() == (root / "hooks/runtime/gate.yaml").read_bytes()
    assert (
        consent.source.read_bytes()
        == (root / "hooks/consent/rack.transition/done.yaml").read_bytes()
    )
    assert not runtime.directory and not consent.directory

    assert "role.yaml" not in by_rel
    assert "ops/rack.transition.yaml" not in by_rel
    # The included hook yaml is the sample the absence check has to be able to find.
    assert runtime.relpath in by_rel
    assert "hooks/other/other.yaml" not in by_rel
