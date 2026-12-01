"""e2e (HATS-1241, HATS-1540, HATS-1548)

flow:   a developer inspecting the dry-run of a role that binds a check script
cmds:
    ai-hats --dry-run-json -r checked
    ai-hats --dry-run-json -r plain
expect: the skill materialized once at the mirror; the checks section names the
        binding the plan cannot show
why:    the mirror is per SKILL, so no part of the plan depends on a checks row
"""  # comment-length: allow — the e2e catalog header format

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.gates]

SKILL_MD = """\
---
name: gate-skill
description: A skill shipping one gate script.
ai_hats:
  schema_version: 1
  type: skill
---

# Gate Skill
"""

#: Both roles share this prompt, so the catalog leaf is not a role-shaped path.
_SHARED_PROMPT = "---\nschema_version: 1\ntype: prompt\nblock: body\n---\nA role.\n"


def _seed_library(project_path: Path) -> None:
    """A flat library: one skill, one workflow hook, two roles.

    ``checked`` names the hook. ``plain`` names the same skill and prompt
    and does not name the hook. The old ``roles/*/config.yaml`` is not
    written: launch refuses that file.
    """
    lib = project_path / "libraries"
    skill_dir = lib / "skills" / "gate-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(SKILL_MD)
    (skill_dir / "data.json").write_text('{"threshold": 3}\n')
    script = skill_dir / "check.sh"
    script.write_text("#!/usr/bin/env bash\nexit 0\n")
    script.chmod(0o755)

    prompt = lib / "shared" / "prompt.md"
    prompt.parent.mkdir()
    prompt.write_text(_SHARED_PROMPT)
    hook = lib / "hooks" / "gate.yaml"
    hook.parent.mkdir()
    hook.write_text(
        "schema_version: 1\n"
        "type: hook\n"
        "kind: workflow\n"
        "app: wt\n"
        "at: pre-merge\n"
        "run: ../skills/gate-skill/check.sh\n"
        "on_error: refuse\n"
    )
    (lib / "checked.yaml").write_text(
        "schema_version: 1\n"
        "type: composite\n"
        "expr: shared::prompt + skills::gate-skill + hooks::gate\n"
    )
    (lib / "plain.yaml").write_text(
        "schema_version: 1\ntype: composite\nexpr: shared::prompt + skills::gate-skill\n"
    )


#: The claude plugin's skills root inside a dry-run session — the surface's own
#: mirror, and since HATS-1540 the root a bound check resolves its script from
#: (``ClaudeSurface.session_skills_root``). ``tmp_project`` pins the provider.
MIRROR_SUFFIX = "/sessions/dry-run/plugin/skills/gate-skill"


def _skill_copies(payload: dict, suffix: str) -> list[str]:
    """Whole-directory copies of the bound skill whose target ends with ``suffix``."""
    return [
        entry["target"]
        for entry in payload["materialized"]
        if entry["kind"] == "copy_tree" and entry["target"].endswith(suffix)
    ]


def _plan_targets(payload: dict) -> list[tuple[str, str]]:
    """``(kind, target)`` for the whole plan — content is role-dependent, paths
    are not, so this is the shape two roles can be compared on."""
    return [(entry["kind"], entry["target"]) for entry in payload["materialized"]]


@pytest.fixture
def project_with_library(tmp_project):
    _seed_library(tmp_project.path)
    return tmp_project


def _dry_run(project, role: str) -> dict:
    result = project.run("--dry-run-json", "-r", role).expect_ok()
    return json.loads(result.stdout)


def test_dry_run_plans_the_one_mirror_copy_the_binding_will_run_from(project_with_library):
    """The bound skill is materialized EXACTLY once, at the surface's mirror.

    ``len == 1`` is the load-bearing half: a second copy_tree of the same skill
    would be the retired checks materialization coming back under another name.
    """
    payload = _dry_run(project_with_library, "checked")

    copies = _skill_copies(payload, MIRROR_SUFFIX)
    assert len(copies) == 1, payload["materialized"]
    # The flat catalog publishes the same tree again. That copy is not the mirror.
    assert len(_skill_copies(payload, "/library/skills/gate-skill")) == 1


def test_binding_a_check_adds_nothing_to_the_plan(project_with_library):
    """The skill mirror is shared. The hook file is the only extra catalog leaf.

    A second copy of the skill, or a ``/checks/`` tree, would be the retired
    checks materialization. The flat catalog does publish the hook declaration.
    """
    bound = _dry_run(project_with_library, "checked")
    unbound = _dry_run(project_with_library, "plain")

    bound_targets = _plan_targets(bound)
    unbound_targets = _plan_targets(unbound)
    extra = [row for row in bound_targets if row not in unbound_targets]
    missing = [row for row in unbound_targets if row not in bound_targets]
    # The hook file is a catalog leaf, plus the shared hook helper library tree
    # mirrored once per hooked session (`hooks/_lib`). No second skill copy.
    assert missing == []
    non_lib = [row for row in extra if not row[1].endswith("/hooks/_lib")]
    assert len(non_lib) == 1, extra
    kind, target = non_lib[0]
    assert kind == "copy_file"
    assert target.endswith("/library/hooks/gate.yaml")
    assert [t for _kind, t in bound_targets if "/checks/" in t] == []


def test_the_report_names_the_binding_the_plan_cannot_show(project_with_library):
    """HATS-1548, the inversion: what the plan lost, the report says outright.

    The pair above shares the skill mirror. The report is what tells the bound
    role from the unbound one before the session starts.
    """
    bound = _dry_run(project_with_library, "checked")
    unbound = _dry_run(project_with_library, "plain")

    assert unbound["checks"] == []
    assert [
        (c["skill"], c["script"], c["app"], c["at"], c["on_error"], c["declared_by"])
        for c in bound["checks"]
    ] == [("gate-skill", "check.sh", "wt", "pre-merge", "refuse", "checked")]


def test_the_report_says_where_the_gate_runs_from_and_that_the_plan_carries_it(
    project_with_library,
):
    """A list of bindings is the weak half — the binding is already in the role.

    What an operator cannot read anywhere is whether the resolution SETTLES under
    this surface: same mirror the plan writes, same leaf spelling. So the record
    reads it off the plan's own mirror entry and says whether the plan covers
    those bytes. Cross-checked against the plan entry rather than asserted twice.
    """
    payload = _dry_run(project_with_library, "checked")

    (check,) = payload["checks"]
    assert check["runs_from"] == _skill_copies(payload, MIRROR_SUFFIX)[0] + "/check.sh"
    assert check["runs_from"].endswith(MIRROR_SUFFIX + "/check.sh")
    assert check["planned"] is True
