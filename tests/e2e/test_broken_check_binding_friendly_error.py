"""e2e (HATS-1541)

A broken ``checks:`` binding refuses typed, never with a traceback.

flow:   a developer starting a session on a role whose check binding is broken
cmds:
    ai-hats --dry-run --role broken
expect: a one-line typed refusal naming the binding, and no `Traceback` anywhere
why:    without it the composition path dumps 63 lines of stack, and the reader
        cannot tell a mistyped binding from a crash in ai-hats itself
"""  # comment-length: allow — the e2e catalog header format

# Missing `run` refuses at read (ProcessingError). Fail-under-revert: drop
# that row from _friendly_error_handlers() and `Traceback` comes back.

from __future__ import annotations

from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.gates]


@pytest.fixture
def broken_binding_project(tmp_project):
    """``tmp_project`` plus a flat role whose workflow hook names a script
    that is not on disk — the refusal the launch path still raises."""
    from ai_hats.models import ProjectConfig

    lib = tmp_project.path / "libraries"
    lib.mkdir(parents=True)
    (lib / "broken.yaml").write_text(
        "schema_version: 1\ntype: composite\nexpr: broken::prompt + hooks::broken\n",
        encoding="utf-8",
    )
    prompt = lib / "broken" / "prompt.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text(
        "---\nschema_version: 1\ntype: prompt\nblock: body\n---\nR.\n",
        encoding="utf-8",
    )
    hook = lib / "hooks" / "broken.yaml"
    hook.parent.mkdir(parents=True)
    hook.write_text(
        "schema_version: 1\n"
        "type: hook\n"
        "kind: workflow\n"
        "app: wt\n"
        "at: create\n"
        "run: ../nowhere-skill/gate.sh\n"
        "on_error: refuse\n",
        encoding="utf-8",
    )

    config = ProjectConfig.from_yaml(tmp_project.yaml)
    config.library_paths = [str(Path("libraries"))]
    config.default_role = "broken"
    config.save(tmp_project.yaml)
    return tmp_project


def test_broken_binding_is_a_typed_refusal_not_a_traceback(broken_binding_project) -> None:
    result = broken_binding_project.run("--dry-run", "--role", "broken", timeout=60.0)

    combined = result.stdout + result.stderr
    assert "Traceback" not in combined, (
        f"the refusal leaked a traceback ({combined.count(chr(10))} lines):\n{combined}"
    )
    assert result.exit_code != 0, f"a binding that cannot install must not pass:\n{combined}"
    # The hook file is who declared it; the run path is what it bound.
    for marker in ("hooks/broken.yaml", "nowhere-skill", "does not exist"):
        assert marker in combined, f"missing {marker!r} in:\n{combined}"
