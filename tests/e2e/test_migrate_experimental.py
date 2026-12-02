"""e2e (HATS-2009)

# comment-length: allow — the e2e header is the test's contract

flow:   a maintainer runs cutover on a copy of the shipped library, migrates a
        standalone library.paths root and user home (~/.ai-hats) and launches
        through the real CLI, and feeds the script a root it must refuse
cmds:
    ai-hats migrate --root <copy> --cutover
    ai-hats migrate --root <standalone> --cutover
    ai-hats migrate --home ~/.ai-hats --out ~/.ai-hats/library
    ai-hats -r dev-python --dry-run-json
    ai-hats migrate --root <synthetic> --only oddball
expect: an already-flat library is left byte-identical and grows no experimental/;
        the second run changes nothing; migrated standalone library.paths and
        ~/.ai-hats/library roots compose cleanly through the real CLI; a
        config.yaml key outside the ADR-0034 D6 table refuses naming the file
why:    the shipped tree is the flat form. Cutover on it must not invent a shadow.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.library]

REPO = Path(__file__).resolve().parent.parent.parent
SCRIPT = REPO / "scripts" / "migrate_experimental.py"
LIBRARY = REPO / "packages" / "ai-hats-library" / "src" / "ai_hats_library"
IGNORE = shutil.ignore_patterns("__pycache__", ".ruff_cache", "*.pyc")


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "ai_hats", "migrate", *args],
        capture_output=True,
        text=True,
        timeout=120,
    )


def _tree(root: Path) -> dict[str, bytes | str]:
    """Every path under ``root`` with its bytes, a symlink by its target."""
    out: dict[str, bytes | str] = {}
    for path in sorted(root.rglob("*")):
        if "__pycache__" in path.parts:
            continue
        rel = str(path.relative_to(root))
        if path.is_symlink():
            out[rel] = f"-> {path.readlink()}"
        elif path.is_file():
            out[rel] = path.read_bytes()
    return out


@pytest.fixture
def library_copy(tmp_path: Path) -> Path:
    """The shipped library without its experimental/ copy."""
    copy = tmp_path / "ai_hats_library"
    shutil.copytree(
        LIBRARY,
        copy,
        symlinks=True,
        ignore=shutil.ignore_patterns("__pycache__", ".ruff_cache", "*.pyc", "experimental"),
    )
    assert not (copy / "experimental").exists()
    return copy


def test_cutover_of_a_flat_library_changes_nothing(library_copy: Path) -> None:
    before = _tree(library_copy)
    first = _run("--root", str(library_copy), "--cutover")
    assert first.returncode == 0, first.stderr
    assert not (library_copy / "experimental").exists()
    assert _tree(library_copy) == before
    second = _run("--root", str(library_copy), "--cutover")
    assert second.returncode == 0, second.stderr
    assert _tree(library_copy) == before


def test_a_construct_outside_the_table_refuses_naming_the_file(tmp_path: Path) -> None:
    root = tmp_path / "synthetic"
    for layer in ("core", "usage"):
        (root / layer).mkdir(parents=True)
    role = root / "core" / "roles" / "oddball"
    role.mkdir(parents=True)
    role_yaml = role / "config.yaml"
    role_yaml.write_text(
        "name: oddball\npriorities: [Speed]\ncomposition:\n  traits: []\n"
        "  rules: []\n  skills: []\n  apps:\n    wt:\n      - run: x.sh\n        at: [pre-merge]\n"
        "        on_error: refuse\ninjection: |\n  # ODDBALL\nmascot: capybara\n"
    )
    refused = _run("--root", str(root), "--only", "oddball")
    assert refused.returncode == 1
    assert "refused:" in refused.stderr and str(role_yaml) in refused.stderr
    assert "'mascot'" in refused.stderr
    assert not (root / "experimental").exists(), "a refusal writes nothing"

    role_yaml.write_text(role_yaml.read_text().replace("mascot: capybara\n", ""))
    without_mode = _run("--root", str(root), "--only", "oddball")
    assert without_mode.returncode == 1
    assert "no run mode in RUN_MODE" in without_mode.stderr, "hitl/automate is a person's call"


def test_an_apps_row_becomes_a_hook_the_composite_names(tmp_path: Path) -> None:
    root = tmp_path / "synthetic"
    for layer in ("core", "usage"):
        (root / layer).mkdir(parents=True)
    trait = root / "usage" / "traits" / "gated"
    trait.mkdir(parents=True)
    (trait / "config.yaml").write_text(
        "name: gated\ncomposition:\n  skills: [tool]\n  apps:\n    wt:\n"
        "      - run: tool/check.sh\n        at: [pre-merge]\n        on_error: refuse\n"
        "injection: |\n  # GATED\n"
    )
    skill = root / "usage" / "skills" / "tool"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: tool\ndescription: d\nlicense: MIT\nai_hats:\n  git_hooks:\n"
        "    pre-push: [check.sh]\n  requires: {cli: [rack]}\n---\n# Tool\n"
    )
    (skill / "check.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
    done = _run("--root", str(root), "--only", "gated")
    assert done.returncode == 0, done.stderr
    written = (root / "experimental" / "usage" / "skills" / "tool" / "SKILL.md").read_text()
    assert written == (
        "---\nname: tool\ndescription: d\nlicense: MIT\nai_hats:\n  schema_version: 1\n"
        "  type: skill\n  requires: {cli: [rack]}\n---\n# Tool\n"
    )
    hook = root / "experimental" / "usage" / "hooks" / "tool" / "check.yaml"
    gate = root / "experimental" / "usage" / "hooks" / "tool" / "check-pre-merge.yaml"
    assert hook.is_file() and "kind: git" in hook.read_text() and "at: pre-push" in hook.read_text()
    assert gate.is_file() and "kind: workflow" in gate.read_text()
    expr = (root / "experimental" / "usage" / "gated.yaml").read_text()
    assert "check\n" in expr or " + check" in expr
    assert "check-pre-merge" in expr


def test_migrated_user_home_and_standalone_library_path_launch_with_real_cli(
    tmp_project, tmp_path: Path
) -> None:
    """User home + standalone library.paths root migrate and launch through the real CLI."""
    import json

    standalone = tmp_path / "ext-lib"
    (standalone / "traits" / "ext-trait").mkdir(parents=True)
    (standalone / "traits" / "ext-trait" / "config.yaml").write_text(
        "name: ext-trait\ninjection: |\n  EXT TRAIT BODY\ncomposition:\n  rules: [ext-rule]\n"
    )
    (standalone / "rules" / "ext-rule").mkdir(parents=True)
    (standalone / "rules" / "ext-rule" / "rule.md").write_text("External rule text.\n")
    (standalone / "roles" / "ext-role").mkdir(parents=True)
    (standalone / "roles" / "ext-role" / "config.yaml").write_text(
        "name: ext-role\n"
        "injection: |\n  EXT ROLE BODY\n"
        "composition:\n"
        "  traits: [trait-base, ext-trait]\n"
    )

    user_home = tmp_path / "user-home"
    ai_hats_home = user_home / ".ai-hats"
    (ai_hats_home / "traits" / "personal-workflow").mkdir(parents=True)
    (ai_hats_home / "traits" / "personal-workflow" / "config.yaml").write_text(
        "name: personal-workflow\n"
        "injection: |\n  PERSONAL WORKFLOW BODY\n"
        "composition:\n"
        "  traits: [ext-trait]\n"
        "  rules: [personal-rule]\n"
    )
    (ai_hats_home / "rules" / "personal-rule").mkdir(parents=True)
    (ai_hats_home / "rules" / "personal-rule" / "rule.md").write_text("Personal rule text.\n")
    (ai_hats_home / "customizations.yaml").write_text(
        "customizations:\n  dev-python:\n    add:\n      traits: [personal-workflow]\n"
    )
    (ai_hats_home / "library_paths.yaml").write_text(f"paths:\n  - {standalone}\n")

    cut = _run("--root", str(standalone), "--cutover")
    assert cut.returncode == 0, cut.stderr
    migrated = _run("--home", str(ai_hats_home), "--out", str(ai_hats_home / "library"))
    assert migrated.returncode == 0, migrated.stderr

    # Drop the old user-home files so launch proves ~/.ai-hats/library + config.yaml stand alone.
    (ai_hats_home / "customizations.yaml").unlink()
    (ai_hats_home / "library_paths.yaml").unlink()
    shutil.rmtree(ai_hats_home / "traits")
    shutil.rmtree(ai_hats_home / "rules")

    env = {"AI_HATS_USER_HOME": str(user_home)}
    maint = tmp_project.run("-r", "dev-python", "--dry-run-json", extra_env=env).expect_ok()
    maint_record = json.loads(maint.stdout)
    maint_members = [
        m["name"] for b in maint_record["composition"]["prompt"]["blocks"] for m in b["members"]
    ]
    assert "personal-workflow::prompt" in maint_members
    assert "rules::personal-rule" in maint_members
    assert "ext-trait::prompt" in maint_members
    assert "rules::ext-rule" in maint_members
    assert maint_record["notes"] == []

    ext = tmp_project.run("-r", "ext-role", "--dry-run-json", extra_env=env).expect_ok()
    ext_record = json.loads(ext.stdout)
    ext_members = [
        m["name"] for b in ext_record["composition"]["prompt"]["blocks"] for m in b["members"]
    ]
    assert "ext-role::prompt" in ext_members
    assert "ext-trait::prompt" in ext_members
    assert "rules::ext-rule" in ext_members
    assert ext_record["notes"] == []


def test_module_and_script_shims_run_cutover(library_copy: Path) -> None:
    """Both ``python -m ai_hats.migrate`` and the repo script shim delegate to the same migrator."""
    for cmd in (
        [sys.executable, "-m", "ai_hats.migrate", "--root", str(library_copy), "--cutover"],
        [sys.executable, str(SCRIPT), "--root", str(library_copy), "--cutover"],
    ):
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
        assert proc.returncode == 0, proc.stderr
