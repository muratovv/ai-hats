"""HATS-1917 — a hook row's tag must name the row, not just its matcher.

A skill may now declare two scripts on one matcher. The tag is what the catch
journal, the gate-broken channel and a refusal message call the hook that acted,
so two rows sharing one label would report a firing without saying which gate
fired — against exactly the telemetry HATS-1634 built.

All five surfaces are checked on the manifest their plan writes: they derive
the rows from one ``manifest_rows``, so this holds the derivation AND that every
surface still puts it in its manifest. The composition is real — a fixture skill
on disk, no patched imports — so this also exercises the validator that now
allows the second row at all.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
from pathlib import Path

import pytest
from ai_hats_core import ComponentKind, CompositionResult, ResolvedComponent
from ai_hats_core.layout import ProjectLayout

from ai_hats.fs_digest import dir_digest
from ai_hats.materialization import WriteKind
from ai_hats.surface_registry import get_surface, surface_names
from ai_hats.surfaces import HookEvent
from ai_hats.surfaces.plan import Executable, ExternalHook, Hooks, OnError, RuntimeHook
from tests._plan_helpers import composition_of, composition_with, planned

SKILL = "two-guards"
EVENT = "PreToolUse"
SESSION_ID = "test-session-id"


def _skill_with_two_bash_hooks(base: Path) -> ResolvedComponent:
    """A skill dir declaring two PreToolUse/Bash scripts, both present on disk."""
    skill_dir = base / SKILL
    skill_dir.mkdir(parents=True, exist_ok=True)
    lines = ["---", f"name: {SKILL}", "ai_hats:", "  runtime_hooks:", f"    {EVENT}:"]
    for script in ("hooks/first_gate.sh", "hooks/second_gate.sh"):
        lines += ["      - matcher: Bash", f"        script: {script}"]
        sp = skill_dir / script
        sp.parent.mkdir(parents=True, exist_ok=True)
        sp.write_text("#!/usr/bin/env bash\nexit 0\n")
        sp.chmod(0o755)  # a declared gate ships executable (HATS-1862 drops one that does not)
    lines += ["---", f"# {SKILL}"]
    (skill_dir / "SKILL.md").write_text("\n".join(lines) + "\n")
    return ResolvedComponent(name=SKILL, component_type=ComponentKind.SKILL, source_path=skill_dir)


def _result(skill: ResolvedComponent) -> CompositionResult:
    return CompositionResult(name="r", priorities=[], rules=[], skills=[skill], injections=[])


@pytest.fixture
def homes(tmp_path: Path, monkeypatch) -> None:
    """The surfaces that project a person's home plan from a pinned one."""
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    monkeypatch.setenv("AI_HATS_CODEX_BASE_HOME", str(codex_home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("CODEX_SQLITE_HOME", raising=False)
    monkeypatch.setenv("AI_HATS_OPENCODE_CONFIG_HOME", str(tmp_path / "config-home"))


def _planned(tmp_path: Path, surface_name: str, composition):
    project = tmp_path / "proj"
    project.mkdir(exist_ok=True)
    layout = ProjectLayout.at(project)
    return planned(
        get_surface(surface_name),
        composition,
        layout=layout,
        root=layout.cache.session(SESSION_ID),
    )


def _rows(tmp_path: Path, surface_name: str) -> list[dict]:
    layout = ProjectLayout.at(tmp_path / "proj")
    composition = composition_of(
        _result(_skill_with_two_bash_hooks(tmp_path / "skills")), layout=layout
    )
    plan = _planned(tmp_path, surface_name, composition)
    manifest = next(
        e for e in plan.entries if e.kind is WriteKind.WRITE_TEXT and e.target.name == "hooks.json"
    )
    document = json.loads(manifest.content)
    # agy's dispatcher reads the flat ``{event: rows}``; the others a versioned envelope.
    rows = document["hooks"] if "version" in document else document
    return rows.get(EVENT, [])


@pytest.mark.parametrize("surface", sorted(surface_names()))
def test_both_rows_survive_with_distinct_tags(tmp_path, homes, surface):
    rows = _rows(tmp_path, surface)
    assert len(rows) == 2, f"{surface}: a row went missing: {rows}"
    tags = [row["tag"] for row in rows]
    assert len(set(tags)) == 2, f"{surface}: two rows share one tag: {tags}"


@pytest.mark.parametrize("surface", sorted(surface_names()))
def test_the_tag_still_starts_with_the_owner_and_skill(tmp_path, homes, surface):
    """The sweeper matches the `ai-hats:` prefix and the display name reads
    segment 1, so extending the tag must not disturb its head."""
    for row in _rows(tmp_path, surface):
        assert row["tag"].startswith(f"ai-hats:{SKILL}:{EVENT}:Bash"), row["tag"]


def _standalone_composition(base: Path):
    bundle = base / "library" / "hooks" / "standalone-guard"
    script = bundle / "hooks" / "guard.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\nexit 2\n")
    script.chmod(0o700)
    (bundle / "sibling.json").write_text('{"present": true}\n')
    run = Executable(
        script.resolve(),
        hashlib.sha256(script.read_bytes()).hexdigest(),
        bundle.resolve(),
        dir_digest(bundle),
    )
    return dataclasses.replace(
        composition_with("standalone"),
        hooks=Hooks((RuntimeHook(HookEvent.PRE_TOOL_USE, "Bash", run),), ()),
    )


@pytest.mark.parametrize("surface", sorted(surface_names()))
def test_a_standalone_hook_is_materialized_and_wired_on_every_surface(tmp_path, homes, surface):
    composition = _standalone_composition(tmp_path)
    plan = _planned(tmp_path, surface, composition)
    bundle = composition.hooks.runtime[0].run.declaration_dir
    target = plan.root / "hooks" / "standalone-guard"

    copied = next(
        entry
        for entry in plan.entries
        if entry.kind is WriteKind.COPY_TREE and entry.source == bundle
    )
    assert copied.target == target
    manifest = next(
        entry
        for entry in plan.entries
        if entry.kind is WriteKind.WRITE_TEXT and entry.target.name == "hooks.json"
    )
    document = json.loads(manifest.content)
    rows = document["hooks"] if "version" in document else document
    assert rows[EVENT] == [
        {
            "matcher": "Bash",
            "command": str(target / "hooks" / "guard.sh"),
            "tag": f"ai-hats:standalone-guard:{EVENT}:Bash:guard",
        }
    ]


@pytest.mark.parametrize("surface", sorted(surface_names()))
def test_a_workflow_only_bundle_is_materialized_on_every_surface(tmp_path, homes, surface):
    runtime_only = _standalone_composition(tmp_path)
    run = runtime_only.hooks.runtime[0].run
    composition = dataclasses.replace(
        runtime_only,
        hooks=Hooks(
            (),
            (ExternalHook("rack", "tasks", "->review", run, OnError.REFUSE, "standalone"),),
        ),
    )

    plan = _planned(tmp_path, surface, composition)

    assert any(
        entry.kind is WriteKind.COPY_TREE
        and entry.source == run.declaration_dir
        and entry.target == plan.root / "hooks" / "standalone-guard"
        for entry in plan.entries
    )
