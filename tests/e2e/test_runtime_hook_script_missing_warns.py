"""e2e (HATS-1862)

flow:   a developer launching a session whose role composes a runtime hook
        whose script is not executable
cmds:
    ai-hats -r hook-role
expect: the session starts, and the pre-launch banner says which gate will not
        run and which file is not executable
why:    the manifest writers used to drop broken hook rows in silence, so the
        session ran with the gate off and nothing surfaced to the developer
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _helpers.fake_surface import install

from ai_hats.paths import PROJECT_CONFIG

pytestmark = pytest.mark.integration

ROLE = "hook-role"
SKILL = "gate-skill"
SCRIPT = "hooks/gate.sh"


def _library_with_non_executable_gate(root: Path) -> Path:
    lib = root / "lib"
    (lib / "trait-base").mkdir(parents=True)
    (lib / "trait-base" / "prompt.md").write_text(
        "---\nschema_version: 1\ntype: prompt\nblock: body\n---\nB.\n"
    )
    (lib / "trait-base.yaml").write_text(
        "schema_version: 1\ntype: composite\nexpr: trait-base::prompt\n"
    )

    skill = lib / "skills" / SKILL
    (skill / "hooks").mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\n"
        f"name: {SKILL}\n"
        "description: A skill declaring one Bash gate.\n"
        "ai_hats:\n"
        "  schema_version: 1\n"
        "  type: skill\n"
        "---\n"
        f"# {SKILL}\n"
    )
    script = skill / SCRIPT
    script.write_text("#!/bin/sh\nexit 0\n")
    script.chmod(0o644)  # deliberately missing +x

    (lib / "hooks" / SKILL).mkdir(parents=True)
    (lib / "hooks" / SKILL / "gate.yaml").write_text(
        "schema_version: 1\n"
        "type: hook\n"
        "kind: runtime\n"
        "at: PreToolUse\n"
        "matcher: Bash\n"
        f"run: ../../skills/{SKILL}/{SCRIPT}\n"
    )

    (lib / ROLE).mkdir(parents=True)
    (lib / ROLE / "prompt.md").write_text(
        "---\nschema_version: 1\ntype: prompt\nblock: body\n---\nR.\n"
    )
    (lib / f"{ROLE}.yaml").write_text(
        "schema_version: 1\n"
        "type: composite\n"
        f"expr: trait-base + {ROLE}::prompt + skills::{SKILL} + hooks::{SKILL}::gate\n"
        "tags: [role]\n"
    )
    return lib


def test_a_gate_without_exec_bit_is_named_at_launch_and_the_session_starts(
    tmp_project, tmp_path: Path, repo_root: Path
) -> None:
    """The whole chain, in a real process: flat compose -> hook diagnostic ->
    the pre-launch banner -> the surface is spawned."""
    lib = _library_with_non_executable_gate(tmp_path)
    (tmp_project.path / PROJECT_CONFIG).write_text(
        "provider: claude\n"
        "ai_hats_dir: .agent/ai-hats\n"
        f"active_role: {ROLE}\n"
        f"default_role: {ROLE}\n"
        "library_paths:\n  - " + str(lib) + "\n"
    )
    surface = install(tmp_project, tmp_path, repo_root)

    done = surface.run_once(role=ROLE)

    banner = done.stdout
    assert SKILL in banner, f"the banner must name the skill:\n{banner[-1500:]}"
    assert SCRIPT in banner, "and the file that is not executable"
    assert "will not run" in banner, "and say plainly that the gate is off"
    assert "fake-surface up" in banner, (
        "the author's fault degrades the session; it does not refuse it"
    )
