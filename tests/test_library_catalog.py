"""The session catalog: folded leaves, cloned into one tree, only for `-re`."""

from __future__ import annotations

import hashlib
from pathlib import Path

from ai_hats_core.layout import ProjectLayout

from ai_hats.fs_digest import dir_digest
from ai_hats.processing import Root, compose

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
    (project / ".agent" / "ai-hats").mkdir(parents=True)
    return ProjectLayout(root=project, base=project / ".agent" / "ai-hats")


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
    assert consent.source.read_bytes() == (
        root / "hooks/consent/rack.transition/done.yaml"
    ).read_bytes()
    assert not runtime.directory and not consent.directory

    assert "role.yaml" not in by_rel
    assert "ops/rack.transition.yaml" not in by_rel
    # The included hook yaml is the sample the absence check has to be able to find.
    assert runtime.relpath in by_rel
    assert "hooks/other/other.yaml" not in by_rel
