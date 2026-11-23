"""Build hooks (HATS-2174): declarative scripts run after apply(plan) on -re sessions."""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest
from ai_hats_core.layout import ProjectLayout

from ai_hats.models import ProjectConfig
from ai_hats.paths import PROJECT_CONFIG
from ai_hats.session_artifacts import RunMode, SessionPolicy
from ai_hats.session_plan import (
    DRY_RUN_MATERIALIZE_SESSION_ID,
    DRY_RUN_SESSION_ID,
    plan_session,
    preview,
    probe_host,
    run_build_hooks,
)
from ai_hats.surface_registry import get_surface
from ai_hats.surfaces import Executable, ExternalHook, Hooks, apply
from tests._plan_helpers import composition_with, skill_of


def _make_skill_with_hook(
    tmp_path: Path, skill_name: str, script_name: str, body: str
) -> tuple[Path, Path]:
    skill_dir = tmp_path / "lib" / "skills" / skill_name
    script = skill_dir / "hooks" / script_name
    script.parent.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {skill_name}\nai_hats:\n  schema_version: 1\n  type: skill\n---\n# {skill_name}\n"
    )
    script.write_text(body)
    script.chmod(0o755)
    return skill_dir, script


def test_build_hook_runs_from_mirror_receives_manifest_and_writes_artifact(tmp_path: Path) -> None:
    """After apply(plan), run_build_hooks runs the mirrored script with the cooked role JSON."""
    main = tmp_path / "main"
    wt = tmp_path / "wt"
    main.mkdir()
    wt.mkdir()
    layout = ProjectLayout.at(main).with_cwd(wt)
    skill_dir, script = _make_skill_with_hook(
        tmp_path,
        "builder",
        "build.py",
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, sys\n"
        "data = json.load(sys.stdin)\n"
        "out = pathlib.Path(data['session_root']) / 'built.json'\n"
        "out.write_text(json.dumps({\n"
        "    'manifest': data,\n"
        "    'script': str(pathlib.Path(__file__).resolve()),\n"
        "    'dont_write_bytecode': os.environ.get('PYTHONDONTWRITEBYTECODE', ''),\n"
        "}))\n",
    )
    skill = skill_of(skill_dir)
    hook = ExternalHook(
        app="build",
        object=None,
        at="materialize",
        run=Executable(path=script.resolve(), content_digest="sha256:abc"),
        on_error=None,
        declared_by="role-x",
    )
    composition = dataclasses.replace(
        composition_with("role-x", skills=(skill,)),
        dsl="re",
        hooks=Hooks(runtime=(), external=(hook,)),
    )
    surface = get_surface("grok")
    root = layout.cache.session("sess-build")
    plan = plan_session(
        composition,
        surface,
        run_mode=RunMode.HITL,
        policy=SessionPolicy(),
        root=root,
        layout=layout,
        host=probe_host(surface=surface, cwd=wt),
    )
    apply(plan)

    run_build_hooks(plan, layout=layout)

    built = json.loads((root / "built.json").read_text())
    manifest = built["manifest"]
    assert manifest["surface"] == "grok"
    assert manifest["run_mode"] == "hitl"
    assert manifest["session_root"] == str(root)
    assert manifest["library_dir"] == str(root / "library")
    assert manifest["project_dir"] == str(main.resolve())
    assert manifest["launch_cwd"] == str(wt.resolve())
    assert manifest["skills"]["skills::builder"]["source"] == str(skill_dir.resolve())
    mirror = Path(manifest["skills"]["skills::builder"]["mirror"])
    assert mirror.is_dir()
    assert manifest["skills_root"] == str(mirror.parent)
    assert Path(built["script"]) == (mirror / "hooks" / "build.py").resolve()
    assert built["dont_write_bytecode"] == "1"


def test_multiple_build_hooks_run_in_order_and_see_prior_mutations(tmp_path: Path) -> None:
    """Two build hooks run sequentially; the second observes files written by the first."""
    layout = ProjectLayout.at(tmp_path / "proj")
    (tmp_path / "proj").mkdir()
    skill_dir, first = _make_skill_with_hook(
        tmp_path,
        "chain",
        "first.sh",
        "#!/usr/bin/env bash\nset -euo pipefail\necho first >> order.txt\n",
    )
    second = skill_dir / "hooks" / "second.sh"
    second.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\ntest -f order.txt\necho second >> order.txt\n"
    )
    second.chmod(0o755)
    skill = skill_of(skill_dir)
    hooks = tuple(
        ExternalHook(
            app="build",
            object=None,
            at="materialize",
            run=Executable(path=p.resolve(), content_digest=f"sha256:{p.name}"),
            on_error=None,
            declared_by=p.stem,
        )
        for p in (first, second)
    )
    composition = dataclasses.replace(
        composition_with("role-chain", skills=(skill,)),
        dsl="re",
        hooks=Hooks(runtime=(), external=hooks),
    )
    surface = get_surface("grok")
    root = layout.cache.session("sess-order")
    plan = plan_session(
        composition,
        surface,
        run_mode=RunMode.HITL,
        policy=SessionPolicy(),
        root=root,
        layout=layout,
        host=probe_host(surface=surface, cwd=layout.cwd),
    )
    apply(plan)

    run_build_hooks(plan, layout=layout)

    assert (root / "order.txt").read_text().splitlines() == ["first", "second"]


def test_build_hook_failure_and_timeout_fail_closed(tmp_path: Path) -> None:
    """Non-zero exit and timeout both raise RuntimeError with detail."""
    layout = ProjectLayout.at(tmp_path / "proj")
    (tmp_path / "proj").mkdir()
    skill_dir, failing = _make_skill_with_hook(
        tmp_path,
        "broken",
        "fail.sh",
        "#!/usr/bin/env bash\necho 'bad schema' >&2\nexit 1\n",
    )
    slow = skill_dir / "hooks" / "slow.sh"
    slow.write_text("#!/usr/bin/env bash\nsleep 5\n")
    slow.chmod(0o755)
    skill = skill_of(skill_dir)
    surface = get_surface("grok")

    def _run(script: Path, *, timeout: float | None = None) -> None:
        hook = ExternalHook(
            app="build",
            object=None,
            at="materialize",
            run=Executable(path=script.resolve(), content_digest="sha256:x"),
            on_error=None,
            declared_by="broken-role",
        )
        comp = dataclasses.replace(
            composition_with("broken-role", skills=(skill,)),
            dsl="re",
            hooks=Hooks(runtime=(), external=(hook,)),
        )
        plan = plan_session(
            comp,
            surface,
            run_mode=RunMode.HITL,
            policy=SessionPolicy(),
            root=layout.cache.session(f"sess-{script.stem}"),
            layout=layout,
            host=probe_host(surface=surface, cwd=layout.cwd),
        )
        apply(plan)
        run_build_hooks(plan, layout=layout, timeout=timeout)

    with pytest.raises(RuntimeError, match="bad schema"):
        _run(failing)

    with pytest.raises(RuntimeError, match="timed out"):
        _run(slow, timeout=0.1)


def test_build_hook_outside_composed_skills_refuses(tmp_path: Path) -> None:
    """A build script outside every mirrored skill fails closed rather than running from source."""
    layout = ProjectLayout.at(tmp_path / "proj")
    (tmp_path / "proj").mkdir()
    stray = tmp_path / "stray.sh"
    stray.write_text("#!/usr/bin/env bash\nexit 0\n")
    stray.chmod(0o755)
    hook = ExternalHook(
        app="build",
        object=None,
        at="materialize",
        run=Executable(path=stray.resolve(), content_digest="sha256:s"),
        on_error=None,
        declared_by="stray-role",
    )
    comp = dataclasses.replace(
        composition_with("stray-role"),
        dsl="re",
        hooks=Hooks(runtime=(), external=(hook,)),
    )
    surface = get_surface("grok")
    plan = plan_session(
        comp,
        surface,
        run_mode=RunMode.HITL,
        policy=SessionPolicy(),
        root=layout.cache.session("sess-stray"),
        layout=layout,
        host=probe_host(surface=surface, cwd=layout.cwd),
    )
    apply(plan)

    with pytest.raises(RuntimeError, match="outside every composed skill"):
        run_build_hooks(plan, layout=layout)


def test_preview_runs_build_hooks_only_when_materializing(tmp_path: Path) -> None:
    """Plain dry-run does not execute build hooks; --materialize does."""
    proj = tmp_path / "proj"
    proj.mkdir()
    ProjectConfig(provider="grok", library_paths=[]).save(proj / PROJECT_CONFIG)
    exp = proj / "libraries" / "experimental"
    skill_dir = exp / "skills" / "probe"
    script = skill_dir / "hooks" / "mark.sh"
    script.parent.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: probe\nai_hats:\n  schema_version: 1\n  type: skill\n---\n# Probe\n"
    )
    marker_file = tmp_path / "ran.txt"
    script.write_text(
        f"#!/usr/bin/env bash\nset -euo pipefail\necho ran > {marker_file}\necho ok > built.txt\n"
    )
    script.chmod(0o755)
    (exp / "hooks").mkdir()
    (exp / "hooks" / "mark.yaml").write_text(
        "schema_version: 1\ntype: hook\nkind: build\nat: materialize\n"
        "run: ../skills/probe/hooks/mark.sh\n"
    )
    (exp / "role.yaml").write_text(
        "schema_version: 1\ntype: composite\nexpr: skills::probe + hooks::mark\n"
    )
    layout = ProjectLayout.at(proj)

    preview(
        layout,
        role="role",
        provider="grok",
        run_mode=RunMode.HITL,
        materialize=False,
        experimental=True,
    )
    assert not marker_file.exists()
    assert not layout.cache.session(DRY_RUN_SESSION_ID).exists()

    preview(
        layout,
        role="role",
        provider="grok",
        run_mode=RunMode.HITL,
        materialize=True,
        experimental=True,
    )
    assert marker_file.read_text().strip() == "ran"
    assert (
        layout.cache.session(DRY_RUN_MATERIALIZE_SESSION_ID) / "built.txt"
    ).read_text().strip() == "ok"
