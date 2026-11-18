"""A non-default SessionPolicy is honoured at the delivery boundary (HATS-1207).

Acceptance (b): for every (surface, run_mode) pair, a policy passed into the
plan is observable in what the session would actually receive — no path
recomputes or re-materializes a suppressed category behind the planner's back.

Asserted at the boundary, never on the policy object: ``SessionPolicy() ==
SessionPolicy()`` is a tautology, and it was the failure mode called out in the
HATS-1167 plan review. Tokens are compared exactly rather than by substring —
``"-s" in arg`` also matches a project path containing ``-s``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_hats_core.layout import ProjectLayout

from ai_hats.assembler import Assembler
from ai_hats.models import ProjectConfig
from ai_hats.paths import PROJECT_CONFIG
from ai_hats.session_artifacts import RunMode, SessionPolicy, assemble_brief
from ai_hats.session_plan import preview

SURFACES = ["claude", "agy", "cline"]


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()

    lib = tmp_path / "lib"
    skill = lib / "skills" / "s"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: s\ndescription: x\nai_hats:\n  schema_version: 1\n  type: skill\n---\n# body\n"
    )
    role = lib / "roles" / "test-role"
    role.mkdir(parents=True)
    (role / "config.yaml").write_text(
        "name: test-role\npriorities:\n  - Quality\n"
        "composition:\n  skills: [s]\ninjection: Role body.\n"
    )
    (lib / "test-role.yaml").write_text(
        "schema_version: 1\ntype: composite\nexpr: test-role::prompt + test-role::priorities + s\n"
    )
    prompt = lib / "test-role" / "prompt.md"
    prompt.parent.mkdir()
    prompt.write_text("---\nschema_version: 1\ntype: prompt\nblock: body\n---\nRole body.\n")
    (lib / "test-role" / "priorities.md").write_text(
        "---\nschema_version: 1\ntype: prompt\nblock: PRIORITIES\n---\n1. Quality\n"
    )

    proj = tmp_path / "proj"
    proj.mkdir()
    ProjectConfig(provider="claude", library_paths=[str(lib)]).save(proj / PROJECT_CONFIG)
    asm = Assembler(proj, library_paths=[lib])
    asm.init()
    asm.set_role("test-role", provider_name="claude")
    return proj


def _hitl(project: Path, surface: str, policy: SessionPolicy) -> dict:
    return preview(
        ProjectLayout.at(project),
        role="test-role",
        provider=surface,
        run_mode=RunMode.HITL,
        policy=policy,
    ).record


def _automate(project: Path, surface: str, policy: SessionPolicy) -> dict:
    layout = ProjectLayout.at(project)
    return preview(
        layout,
        role="test-role",
        provider=surface,
        run_mode=RunMode.AUTOMATE,
        brief=assemble_brief(layout, task="demo", ticket_id=""),
        policy=policy,
    ).record


# HITL: the role must leave the launch command, per surface's own context-only flag.
# agy shares `--add-dir` between GEMINI.md (context) and .agents/hooks.json (hooks),
# so its context-off and both-off boundaries are pinned separately below.
_HITL_CONTEXT_FLAG = {
    "claude": "--system-prompt-file",
    "cline": "-s",
}


@pytest.mark.parametrize("surface", list(_HITL_CONTEXT_FLAG))
def test_hitl_context_false_drops_the_role_flag(project: Path, surface: str):
    on = _hitl(project, surface, SessionPolicy())
    off = _hitl(project, surface, SessionPolicy(context=False))

    flag = _HITL_CONTEXT_FLAG[surface]
    assert flag in on["launch"], "baseline: the flag is there under the default policy"
    assert flag not in off["launch"]


def test_hitl_context_false_keeps_cline_interactive(project: Path):
    """M5 regression: -i is launch mode, not context — suppressing one must not drop the other."""
    off = _hitl(project, "cline", SessionPolicy(context=False))

    assert "-i" in off["launch"]


def test_hitl_context_false_writes_no_gemini_md(project: Path):
    off = _hitl(project, "agy", SessionPolicy(context=False))

    assert not any(Path(e["target"]).name == "GEMINI.md" for e in off["materialized"])
    assert off["prompt"] is None, "no context file, so the record names none"
    assert "--add-dir" in off["launch"], (
        "hooks=True still delivers .agents/hooks.json via --add-dir"
    )


def test_agy_drops_add_dir_when_context_and_hooks_are_both_off(project: Path):
    both_off = _hitl(project, "agy", SessionPolicy(context=False, hooks=False))
    auto_no_hooks = _automate(project, "agy", SessionPolicy(hooks=False))

    assert "--add-dir" not in both_off["launch"]
    assert "--add-dir" not in auto_no_hooks["launch"]


@pytest.mark.parametrize("surface", ["agy", "cline"])
def test_automate_context_false_drops_the_role_sections(project: Path, surface: str):
    on = _automate(project, surface, SessionPolicy())
    off = _automate(project, surface, SessionPolicy(context=False))

    assert any("Role body." in arg for arg in on["launch"]), "baseline"
    assert not any("Role body." in arg for arg in off["launch"])


def test_claude_automate_context_false_carries_no_role_text(project: Path):
    off = _automate(project, "claude", SessionPolicy(context=False))

    assert not any(arg.startswith("system_prompt=") for arg in off["launch"])


def test_claude_automate_hooks_false_passes_no_settings(project: Path):
    off = _automate(project, "claude", SessionPolicy(hooks=False))

    assert not any(arg.startswith("settings=") for arg in off["launch"])
