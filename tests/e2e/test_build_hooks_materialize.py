"""e2e (HATS-2174)

flow:   a role author declaring `kind: build` (`at: materialize`) hooks in flat mode (inside a skill or a standalone hook bundle) to compile or transform the cooked session directory before the harness starts
cmds:
    ai-hats --dry-run-json -p grok -r build-demo
    ai-hats --dry-run-json --materialize -p grok -r build-demo
    ai-hats --dry-run-json --materialize -p grok -r "dev-python"
    ai-hats --dry-run-json --materialize -p grok -r "dev-python + clear_session_build"
    ai-hats --dry-run-json --materialize -p grok -r standalone-build-demo
expect: plain --dry-run executes no build hooks; --materialize runs build hooks from their skill or standalone hook-bundle mirror in expr order with the cooked role JSON on stdin (with skills_root="" when no skills are composed); `maintainer + clear_session_build` removes the materialized library directory that `maintainer` alone populated; a failing build hook aborts materialization fail-closed.
why:    without a declarative build phase after apply(plan) that also supports standalone hook bundles, external rule engines either fall back to lazy compilation on the first runtime hook, hardcode engine-specific paths inside session_plan.py, or ship dummy skills that pollute the LLM skill catalog.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from ai_hats_core.layout import ProjectLayout

from ai_hats.session_plan import DRY_RUN_MATERIALIZE_SESSION_ID, DRY_RUN_SESSION_ID

pytestmark = [pytest.mark.integration, pytest.mark.library]


def _write_skill(exp: Path, name: str, scripts: dict[str, str]) -> None:
    skill_dir = exp / "skills" / name
    (skill_dir / "hooks").mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {name}\nai_hats:\n  schema_version: 1\n  type: skill\n---\n# {name}\n"
    )
    for filename, body in scripts.items():
        script = skill_dir / "hooks" / filename
        script.write_text(body)
        script.chmod(0o755)


def test_e2e_build_hooks_order_and_plain_dry_run_noop(tmp_project):
    exp = tmp_project.path / "libraries"
    sentinel = tmp_project.path / "build-ran.txt"
    _write_skill(
        exp,
        "builder",
        {
            "first.py": (
                "#!/usr/bin/env python3\n"
                "import json, pathlib, sys\n"
                "data = json.load(sys.stdin)\n"
                f"pathlib.Path({str(sentinel)!r}).write_text('ran')\n"
                "root = pathlib.Path(data['session_root'])\n"
                "(root / 'manifest.json').write_text(json.dumps(data))\n"
                "(root / 'order.txt').write_text('first\\n')\n"
            ),
            "second.sh": (
                "#!/usr/bin/env bash\n"
                "set -euo pipefail\n"
                "test -f order.txt\n"
                "echo second >> order.txt\n"
            ),
        },
    )
    (exp / "hooks").mkdir(parents=True, exist_ok=True)
    (exp / "hooks" / "h1.yaml").write_text(
        "schema_version: 1\ntype: hook\nkind: build\nat: materialize\n"
        "run: ../skills/builder/hooks/first.py\n"
    )
    (exp / "hooks" / "h2.yaml").write_text(
        "schema_version: 1\ntype: hook\nkind: build\nat: materialize\n"
        "run: ../skills/builder/hooks/second.sh\n"
    )
    (exp / "build-demo.yaml").write_text(
        "schema_version: 1\ntype: composite\nexpr: skills::builder + hooks::h1 + hooks::h2\n"
    )

    layout = ProjectLayout.at(tmp_project.path)
    cache_std = layout.cache.session(DRY_RUN_SESSION_ID)
    cache_mat = layout.cache.session(DRY_RUN_MATERIALIZE_SESSION_ID)

    # HATS-2174: plain --dry-run must never run build hooks; --materialize runs them in expr order.
    tmp_project.run("--dry-run-json", "-p", "grok", "-r", "build-demo").expect_ok()
    assert not sentinel.exists()
    assert not cache_std.exists()
    assert not cache_mat.exists()

    tmp_project.run("--dry-run-json", "--materialize", "-p", "grok", "-r", "build-demo").expect_ok()
    assert sentinel.read_text() == "ran"
    assert (cache_mat / "order.txt").read_text().splitlines() == ["first", "second"]
    manifest = json.loads((cache_mat / "manifest.json").read_text())
    assert manifest["surface"] == "grok"
    assert manifest["library_dir"] == str(cache_mat / "library")
    assert "skills::builder" in manifest["skills"]


def test_e2e_clear_session_build_removes_materialized_library(tmp_project):
    exp = tmp_project.path / "libraries"
    _write_skill(
        exp,
        "clear-session",
        {
            "clear.py": (
                "#!/usr/bin/env python3\n"
                "import json, pathlib, shutil, sys\n"
                "data = json.load(sys.stdin)\n"
                "lib = pathlib.Path(data['library_dir'])\n"
                "if lib.exists():\n"
                "    shutil.rmtree(lib)\n"
            ),
        },
    )
    (exp / "hooks").mkdir(parents=True, exist_ok=True)
    (exp / "hooks" / "clear-session.yaml").write_text(
        "schema_version: 1\ntype: hook\nkind: build\nat: materialize\n"
        "run: ../skills/clear-session/hooks/clear.py\n"
    )
    (exp / "clear_session_build.yaml").write_text(
        "schema_version: 1\ntype: composite\nexpr: skills::clear-session + hooks::clear-session\n"
    )

    cache_mat = ProjectLayout.at(tmp_project.path).cache.session(DRY_RUN_MATERIALIZE_SESSION_ID)
    lib_dir = cache_mat / "library"

    # Positive control: maintainer alone materializes a non-empty library dir
    tmp_project.run("--dry-run-json", "--materialize", "-p", "grok", "-r", "dev-python").expect_ok()
    assert lib_dir.is_dir()
    assert any(lib_dir.rglob("*"))

    # With clear_session_build attached, the build hook clears library_dir in build phase
    tmp_project.run(
        "--dry-run-json",
        "--materialize",
        "-p",
        "grok",
        "-r",
        "dev-python + clear_session_build",
    ).expect_ok()
    assert not lib_dir.exists()


def test_e2e_failing_build_hook_refuses_materialize(tmp_project):
    exp = tmp_project.path / "libraries"
    _write_skill(
        exp,
        "broken",
        {
            "fail.sh": "#!/usr/bin/env bash\necho 'boom-build-error' >&2\nexit 1\n",
        },
    )
    (exp / "hooks").mkdir(parents=True, exist_ok=True)
    (exp / "hooks" / "fail.yaml").write_text(
        "schema_version: 1\ntype: hook\nkind: build\nat: materialize\n"
        "run: ../skills/broken/hooks/fail.sh\n"
    )
    (exp / "failing-role.yaml").write_text(
        "schema_version: 1\ntype: composite\nexpr: skills::broken + hooks::fail\n"
    )

    res = tmp_project.run("--dry-run-json", "--materialize", "-p", "grok", "-r", "failing-role")
    assert res.exit_code != 0
    assert "boom-build-error" in (res.stderr + res.stdout)


def test_e2e_standalone_build_hook_bundle_without_skills(tmp_project):
    exp = tmp_project.path / "libraries"
    bundle = exp / "hooks" / "standalone-builder"
    script = bundle / "hooks" / "build.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    sentinel = tmp_project.path / "standalone-build-ran.txt"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        "data = json.load(sys.stdin)\n"
        f"pathlib.Path({str(sentinel)!r}).write_text('ran')\n"
        "root = pathlib.Path(data['session_root'])\n"
        "(root / 'standalone-built.json').write_text(json.dumps({\n"
        "    'manifest': data,\n"
        "    'script': str(pathlib.Path(__file__).resolve()),\n"
        "}))\n"
    )
    script.chmod(0o755)
    (bundle / "materialize.yaml").write_text(
        "schema_version: 1\ntype: hook\nkind: build\nat: materialize\nrun: hooks/build.py\n"
    )
    (exp / "standalone-build-demo.yaml").write_text(
        "schema_version: 1\ntype: composite\nexpr: hooks::standalone-builder::materialize\n"
    )

    layout = ProjectLayout.at(tmp_project.path)
    cache_mat = layout.cache.session(DRY_RUN_MATERIALIZE_SESSION_ID)

    tmp_project.run("--dry-run-json", "-p", "grok", "-r", "standalone-build-demo").expect_ok()
    assert not sentinel.exists()

    tmp_project.run(
        "--dry-run-json", "--materialize", "-p", "grok", "-r", "standalone-build-demo"
    ).expect_ok()
    assert sentinel.read_text() == "ran"
    built = json.loads((cache_mat / "standalone-built.json").read_text())
    manifest = built["manifest"]
    assert manifest["surface"] == "grok"
    assert manifest["skills"] == {}
    assert manifest["skills_root"] == ""
    assert (
        Path(built["script"])
        == (cache_mat / "hooks" / "standalone-builder" / "hooks" / "build.py").resolve()
    )
