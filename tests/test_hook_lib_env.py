"""Hook shared-library mirror and ``AI_HATS_HOOK_HOME`` / ``AI_HATS_HOOK_LIB`` injection."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from ai_hats.env import ENV_BYPASS_JOURNAL, ENV_HOOK_HOME, ENV_HOOK_LIB, ENV_SESSION_CACHE_DIR
from ai_hats.fs_digest import dir_digest
from ai_hats.hook_exec import HookVerdict, run_hook
from ai_hats.materialization import WriteKind
from ai_hats.paths.constants import HOOKS_LIB_DIRNAME, HOOKS_MIRROR_DIRNAME
from ai_hats.session_identity import ENV_SESSION_IDENTITY
from ai_hats.surfaces.hook_channel import HookEvent
from ai_hats.surfaces.mirror import hook_entries
from ai_hats.surfaces.plan import (
    CompositionPlan,
    Executable,
    Hooks,
    Prompt,
    RuntimeHook,
)
from ai_hats_core.deadline import Deadline


def _plan_with_runtime(bundle_dir: Path, script: Path) -> CompositionPlan:
    return CompositionPlan(
        identity="worker",
        prompt=Prompt(()),
        skills=(),
        hooks=Hooks(
            runtime=(
                RuntimeHook(
                    at=HookEvent.PRE_TOOL_USE,
                    matcher="Bash",
                    run=Executable(
                        path=script,
                        content_digest="deadbeef",
                        declaration_dir=bundle_dir,
                        declaration_digest=dir_digest(bundle_dir),
                    ),
                ),
            ),
            external=(),
        ),
        trace=(),
    )


def test_hook_entries_mirrors_shared_lib_alongside_bundles(tmp_path: Path) -> None:
    bundle = tmp_path / "src-hooks" / "guard"
    bundle.mkdir(parents=True)
    script = bundle / "gate.sh"
    script.write_text("#!/usr/bin/env bash\nexit 0\n")
    script.chmod(0o755)

    hook_lib = tmp_path / "lib" / "hooks"
    hook_lib.mkdir(parents=True)
    (hook_lib / "bypass_journal.py").write_text("X = 1\n")

    plan = _plan_with_runtime(bundle, script)
    hooks_root = tmp_path / "session" / HOOKS_MIRROR_DIRNAME
    entries = hook_entries(plan, hooks_root, hook_lib=hook_lib)

    by_target = {e.target: e for e in entries}
    assert hooks_root / "guard" in by_target
    lib_entry = by_target[hooks_root / HOOKS_LIB_DIRNAME]
    assert lib_entry.kind is WriteKind.COPY_TREE
    assert lib_entry.source == hook_lib
    assert lib_entry.tree_digest == dir_digest(hook_lib)


def test_hook_entries_skips_lib_when_composition_has_no_hooks(tmp_path: Path) -> None:
    hook_lib = tmp_path / "lib" / "hooks"
    hook_lib.mkdir(parents=True)
    (hook_lib / "bypass_journal.py").write_text("X = 1\n")

    plan = CompositionPlan(
        identity="plain",
        prompt=Prompt(()),
        skills=(),
        hooks=Hooks(runtime=(), external=()),
        trace=(),
    )
    entries = hook_entries(plan, tmp_path / "session" / HOOKS_MIRROR_DIRNAME, hook_lib=hook_lib)
    assert entries == []


def test_hook_entries_rejects_bundle_named_like_shared_lib(tmp_path: Path) -> None:
    bundle = tmp_path / HOOKS_LIB_DIRNAME
    bundle.mkdir()
    script = bundle / "gate.sh"
    script.write_text("#!/usr/bin/env bash\nexit 0\n")
    script.chmod(0o755)

    plan = _plan_with_runtime(bundle, script)
    with pytest.raises(ValueError, match="reserved mirror name"):
        hook_entries(plan, tmp_path / "session" / HOOKS_MIRROR_DIRNAME)


def test_run_hook_injects_hook_home_frozen_lib_pythonpath_and_journal(tmp_path: Path) -> None:
    cache = tmp_path / "session-cache"
    frozen_lib = cache / HOOKS_MIRROR_DIRNAME / HOOKS_LIB_DIRNAME
    frozen_lib.mkdir(parents=True)
    (frozen_lib / "bypass_journal.sh").write_text("# frozen\n")
    (frozen_lib / "probe_helper.py").write_text("MARKER = 'frozen-lib-ok'\n")

    script_dir = cache / HOOKS_MIRROR_DIRNAME / "my-bundle"
    script_dir.mkdir(parents=True)
    script = script_dir / "probe.py"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, probe_helper\n"
        "print(json.dumps({\n"
        "    'home': os.environ.get('AI_HATS_HOOK_HOME'),\n"
        "    'lib': os.environ.get('AI_HATS_HOOK_LIB'),\n"
        "    'journal': os.environ.get('AI_HATS_BYPASS_JOURNAL'),\n"
        "    'pythonpath_head': os.environ.get('PYTHONPATH', '').split(os.pathsep)[0],\n"
        "    'marker': probe_helper.MARKER,\n"
        "}))\n"
    )
    script.chmod(0o755)

    res = run_hook(
        script,
        point="PreToolUse",
        budget=10.0,
        deadline=Deadline.without_lock(10.0, why="unit test"),
        project_dir=tmp_path,
        environ={
            "PATH": os.environ.get("PATH", ""),
            ENV_SESSION_CACHE_DIR: str(cache),
            "PYTHONPATH": "/existing/path",
        },
    )
    assert res.verdict is HookVerdict.PASS, res.reason
    data = json.loads(res.said)
    assert data == {
        "home": str(script_dir),
        "lib": str(frozen_lib),
        "journal": str(frozen_lib / "bypass_journal.sh"),
        "pythonpath_head": str(frozen_lib),
        "marker": "frozen-lib-ok",
    }


def test_run_hook_resolves_frozen_lib_from_session_identity_envelope(tmp_path: Path) -> None:
    cache = tmp_path / "session-cache"
    frozen_lib = cache / HOOKS_MIRROR_DIRNAME / HOOKS_LIB_DIRNAME
    frozen_lib.mkdir(parents=True)
    (frozen_lib / "bypass_journal.sh").write_text("# frozen\n")

    script = tmp_path / "probe.sh"
    script.write_text('#!/usr/bin/env bash\necho "${AI_HATS_HOOK_LIB}|${AI_HATS_BYPASS_JOURNAL}"\n')
    script.chmod(0o755)

    identity = json.dumps({"v": 1, "session_cache_dir": str(cache)})
    res = run_hook(
        script,
        point="->review",
        budget=10.0,
        deadline=Deadline.without_lock(10.0, why="unit test"),
        project_dir=tmp_path,
        environ={
            "PATH": os.environ.get("PATH", ""),
            ENV_SESSION_IDENTITY: identity,
        },
    )
    assert res.verdict is HookVerdict.PASS, res.reason
    assert res.said == f"{frozen_lib}|{frozen_lib / 'bypass_journal.sh'}"
