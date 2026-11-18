"""A flat override gate must refuse when its script disappears.

The reference composer does not see ``type: override``. Swallowing the flat
plan's error and asking that composer drops the gate.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from ai_hats.models import ProjectConfig
from ai_hats.paths import PROJECT_CONFIG


def _library(root: Path, script: Path, marker: Path) -> None:
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(f"#!/usr/bin/env bash\necho ran > {marker}\nexit 1\n")
    script.chmod(0o755)
    hooks = root / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "rework-gate.yaml").write_text(
        "schema_version: 1\ntype: hook\nkind: git\nat: pre-commit\nrun: ../check.sh\n"
    )
    (hooks / "rework-wt.yaml").write_text(
        "schema_version: 1\ntype: hook\nkind: workflow\napp: wt\nat: pre-merge\n"
        "on_error: refuse\nrun: ../check.sh\n"
    )
    (root / "overrides").mkdir()
    (root / "overrides" / "arm.yaml").write_text(
        'schema_version: 1\ntype: override\napply: "^keeper$"\nexpr: "+ rework-gate + rework-wt"\n'
    )
    (root / "keeper.yaml").write_text("schema_version: 1\ntype: composite\nexpr: keeper::prompt\n")
    prompt = root / "keeper" / "prompt.md"
    prompt.parent.mkdir()
    prompt.write_text("---\nschema_version: 1\ntype: prompt\nblock: body\n---\nKEEPER\n")
    role = root / "roles" / "keeper"
    role.mkdir(parents=True)
    (role / "config.yaml").write_text(
        "name: keeper\npriorities: [Quality]\ninjection: Role.\n"
        "composition:\n  traits: []\n  rules: []\n  skills: []\n"
    )


def _project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path]:
    monkeypatch.setenv("AI_HATS_USER_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    project = tmp_path / "proj"
    (project / ".githooks").mkdir(parents=True)
    script = project / "libraries" / "check.sh"
    marker = project / "ran.txt"
    _library(project / "libraries", script, marker)
    ProjectConfig(provider="claude", library_paths=[], default_role="keeper").save(
        project / PROJECT_CONFIG
    )
    return project, script, marker


def test_git_override_gate_refuses_when_its_script_disappears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Healthy: the override gate runs and exits 1. Broken: deleting the script refuses."""
    from ai_hats.cli.githooks_hook import main

    project, script, marker = _project(tmp_path, monkeypatch)
    argv = [
        "pre-commit",
        "--project-dir",
        str(project),
        "--githooks-dir",
        str(project / ".githooks"),
    ]

    healthy = main(argv)
    assert healthy == 1
    assert marker.read_text() == "ran\n"

    marker.unlink()
    script.unlink()
    broken = main(argv)
    assert broken != 0
    assert not marker.exists()


def test_wt_override_check_refuses_when_its_script_disappears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Healthy: the override check resolves. Broken: deleting the script refuses."""
    from ai_hats.check_resolve import CheckResolutionError, resolve_checks_at

    project, script, _marker = _project(tmp_path, monkeypatch)
    healthy = resolve_checks_at(project, "wt", "pre-merge", identity=None)
    assert [check.script_path for check in healthy] == [script.resolve()]

    script.unlink()
    with pytest.raises(CheckResolutionError):
        resolve_checks_at(project, "wt", "pre-merge", identity=None)
