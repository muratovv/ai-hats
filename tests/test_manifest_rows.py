"""``manifest_rows``: the one writer behind every surface's hook manifest.

A declared hook whose script is missing refuses at load; a script without the
exec bit emits a diagnostic and wires no row.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_hats_core.layout import ProjectLayout

from ai_hats.processing import ProcessingError, Root, compose
from ai_hats.provenance import ComponentLayer
from ai_hats.surfaces.mirror import manifest_rows

EVENT = "PreToolUse"
MATCHER = "Bash|run_command"


def _library(
    root: Path,
    *,
    with_hook: bool = True,
    with_skill: bool = True,
    name: str = "safety-guard",
    script: str = "hooks/guard.sh",
) -> Path:
    lib = root / "lib"
    (lib / "r").mkdir(parents=True)
    (lib / "r" / "prompt.md").write_text(
        "---\nschema_version: 1\ntype: prompt\nblock: body\n---\n# r\n"
    )
    terms = ["r::prompt"]
    if with_hook:
        hook_dir = lib / "hooks" / name
        hook_dir.mkdir(parents=True)
        payload_dir = lib / "skills" / name if with_skill else hook_dir
        path = payload_dir / script
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("#!/bin/sh\nexit 2\n")
        path.chmod(0o700)
        if with_skill:
            (payload_dir / "SKILL.md").write_text(
                f"---\nname: {name}\ndescription: Guard skill\n"
                "ai_hats:\n  schema_version: 1\n  type: skill\n---\n"
                f"# {name}\n"
            )
            terms.append(f"skills::{name}")
        run = f"../../skills/{name}/{script}" if with_skill else script
        (hook_dir / "guard.yaml").write_text(
            "schema_version: 1\n"
            "type: hook\n"
            "kind: runtime\n"
            f"at: {EVENT}\n"
            f"matcher: '{MATCHER}'\n"
            f"run: {run}\n"
        )
        terms.append(f"hooks::{name}::guard")
    (lib / "r.yaml").write_text(
        f"schema_version: 1\ntype: composite\nexpr: {' + '.join(terms)}\ntags: [role]\n"
    )
    return lib


def _composed(tmp_path: Path, lib: Path):
    diagnostics: list = []
    composition = compose(
        "r",
        [Root(lib, ComponentLayer.BUILT_IN)],
        layout=ProjectLayout.at(tmp_path / "proj"),
        diagnostics=diagnostics,
    )
    return composition, [d.text for d in diagnostics if "hook" in d.text]


def test_a_healthy_skill_yields_its_row_and_no_notice(tmp_path: Path) -> None:
    lib = _library(tmp_path)
    skills_dir = tmp_path / "session" / "skills"

    composition, notices = _composed(tmp_path, lib)
    rows = manifest_rows(composition, skills_dir)

    assert notices == []
    assert rows == {
        EVENT: [
            {
                "matcher": MATCHER,
                "command": str(skills_dir / "safety-guard" / "hooks" / "guard.sh"),
                "tag": f"ai-hats:safety-guard:{EVENT}:{MATCHER}:guard",
            }
        ]
    }


def test_a_hook_without_a_skill_runs_from_its_own_mirror(tmp_path: Path) -> None:
    lib = _library(tmp_path, with_skill=False)
    skills_dir = tmp_path / "session" / "skills"
    hooks_dir = tmp_path / "session" / "hooks"

    composition, notices = _composed(tmp_path, lib)
    rows = manifest_rows(composition, skills_dir, hooks_dir)

    assert composition.skills == ()
    assert notices == []
    assert rows == {
        EVENT: [
            {
                "matcher": MATCHER,
                "command": str(hooks_dir / "safety-guard" / "hooks" / "guard.sh"),
                "tag": f"ai-hats:safety-guard:{EVENT}:{MATCHER}:guard",
            }
        ]
    }


def test_a_script_missing_from_the_skill_refuses_at_compose(tmp_path: Path) -> None:
    lib = _library(tmp_path)
    (lib / "skills" / "safety-guard" / "hooks" / "guard.sh").unlink()  # safe-delete: ok tmp-fixture

    with pytest.raises(ProcessingError, match="guard.sh"):
        _composed(tmp_path, lib)


def test_a_script_without_the_exec_bit_is_a_notice_naming_it(tmp_path: Path) -> None:
    lib = _library(tmp_path)
    (lib / "skills" / "safety-guard" / "hooks" / "guard.sh").chmod(0o644)

    composition, notices = _composed(tmp_path, lib)

    assert manifest_rows(composition, tmp_path / "session" / "skills") == {}
    [notice] = notices
    assert "not executable" in notice and "will not run" in notice


def test_no_composition_declares_nothing(tmp_path: Path) -> None:
    lib = _library(tmp_path, with_hook=False)
    composition, notices = _composed(tmp_path, lib)
    assert manifest_rows(composition, tmp_path / "skills") == {} and notices == []


def test_the_rows_are_the_same_for_every_projection_of_one_composition(tmp_path: Path) -> None:
    """One derivation, so a dry-run and a launch cannot answer differently."""
    lib = _library(tmp_path)
    composition, _notices = _composed(tmp_path, lib)

    assert manifest_rows(composition, tmp_path / "a") == manifest_rows(composition, tmp_path / "a")
    assert manifest_rows(composition, tmp_path / "a") != manifest_rows(composition, tmp_path / "b")
