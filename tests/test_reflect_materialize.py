"""Unit: what ``ai-hats reflect role`` hands the auditor from a flat plan."""

from __future__ import annotations

from pathlib import Path

import yaml

from ai_hats.cli.reflect import _materialize_plan
from ai_hats.surfaces.plan import (
    CompositionPlan,
    Hooks,
    Prompt,
    PromptBlock,
    PromptMember,
    Skill,
    TraceEntry,
)

SKILL_BODY = "# Demo Skill\n\nThe full body that only reflect needs.\n"
RULE_BODY = "# Demo Rule\n\nThe body the prompt delivers under ## RULES.\n"
LIBRARY_DIR = (
    Path(__file__).resolve().parent.parent
    / "packages"
    / "ai-hats-library"
    / "src"
    / "ai_hats_library"
)


def _plan(tmp_path: Path, *, rules=(), skills=(), priorities=(), trace=()) -> CompositionPlan:
    blocks = []
    if priorities:
        numbered = "\n".join(f"{i + 1}. {p}" for i, p in enumerate(priorities))
        blocks.append(
            PromptBlock("PRIORITIES", (PromptMember("demo::priorities", numbered, None),))
        )
    if rules:
        blocks.append(PromptBlock("RULES", tuple(rules)))
    if not blocks:
        blocks.append(PromptBlock(None, (PromptMember("demo::prompt", "body", None),)))
    return CompositionPlan(
        identity="demo-role",
        prompt=Prompt(tuple(blocks)),
        skills=tuple(skills),
        hooks=Hooks((), ()),
        trace=tuple(trace),
    )


def test_reflect_writes_rule_body_from_plan(tmp_path: Path) -> None:
    plan = _plan(tmp_path, rules=(PromptMember("rules::demo_rule", RULE_BODY, "demo_rule"),))
    target_dir = _materialize_plan(tmp_path / "out", plan, "demo-role")
    assert (target_dir / "rules" / "demo_rule.md").read_text() == RULE_BODY


def test_reflect_writes_non_rule_prompt_blocks_and_lists_them_in_manifest(tmp_path: Path) -> None:
    plan = CompositionPlan(
        identity="demo-role",
        prompt=Prompt(
            (
                PromptBlock(
                    None,
                    (
                        PromptMember("demo-role::prompt", "# ROLE: DEMO\n", None),
                        PromptMember("dev::shell::prompt", "## SHELL\n", None),
                    ),
                ),
                PromptBlock(
                    "GUARDRAILS",
                    (PromptMember("demo::guard", "No force push.\n", None),),
                ),
            )
        ),
        skills=(),
        hooks=Hooks((), ()),
        trace=(),
    )
    target_dir = _materialize_plan(tmp_path / "out", plan, "demo-role")
    assert (target_dir / "prompts" / "demo-role__prompt.md").read_text() == "# ROLE: DEMO\n"
    assert (target_dir / "prompts" / "dev__shell__prompt.md").read_text() == "## SHELL\n"
    assert (target_dir / "prompts" / "demo__guard.md").read_text() == "No force push.\n"
    manifest = yaml.safe_load((target_dir / "manifest.yaml").read_text())
    assert manifest["composition"]["prompts"] == [
        {"name": "demo-role::prompt", "block": "body", "file": "prompts/demo-role__prompt.md"},
        {"name": "dev::shell::prompt", "block": "body", "file": "prompts/dev__shell__prompt.md"},
        {"name": "demo::guard", "block": "GUARDRAILS", "file": "prompts/demo__guard.md"},
    ]


def test_reflect_writes_skill_body_from_plan(tmp_path: Path) -> None:
    skill_dir = tmp_path / "lib" / "skills" / "demo_skill"
    skill_dir.mkdir(parents=True)
    plan = _plan(
        tmp_path,
        skills=(Skill("skills::demo_skill", skill_dir, "d", document=SKILL_BODY),),
    )
    target_dir = _materialize_plan(tmp_path / "out", plan, "demo-role")
    assert (target_dir / "skills" / "demo_skill.md").read_text() == SKILL_BODY


def test_reflect_manifest_carries_trace_and_priorities(tmp_path: Path) -> None:
    trace = (
        TraceEntry("trait-agent", "demo-role", removed_by=None),
        TraceEntry("rules::demo_rule", "trait-agent", removed_by=None),
        TraceEntry("dev::shell", "demo-role", removed_by="overrides::project"),
    )
    plan = _plan(tmp_path, priorities=("Reliability", "Cleanliness"), trace=trace)
    target_dir = _materialize_plan(tmp_path / "out", plan, "demo-role")
    manifest = yaml.safe_load((target_dir / "manifest.yaml").read_text())
    assert manifest["identity"] == "demo-role"
    assert manifest["priorities"] == ["Reliability", "Cleanliness"]
    assert manifest["trace"] == [
        {"term": "trait-agent", "brought_by": "demo-role", "removed_by": None},
        {"term": "rules::demo_rule", "brought_by": "trait-agent", "removed_by": None},
        {"term": "dev::shell", "brought_by": "demo-role", "removed_by": "overrides::project"},
    ]


def test_reflect_audits_the_overridden_flat_composition(tmp_path: Path, monkeypatch) -> None:
    """The audit reads the composition the session runs, including flat project overrides."""
    from ai_hats.assembler import Assembler
    from ai_hats.cli.reflect import _audit_target
    from ai_hats.models import ProjectConfig
    from ai_hats.paths import PROJECT_CONFIG

    project = tmp_path / "proj"
    project.mkdir()
    monkeypatch.setenv("AI_HATS_LIBRARY_ROOT", str(LIBRARY_DIR))
    overrides = project / "libraries" / "overrides"
    overrides.mkdir(parents=True)
    (overrides / "add-proxmox.yaml").write_text(
        'schema_version: 1\ntype: override\napply: "^maintainer$"\n'
        'expr: "+ env_rule_proxmox_infra"\n'
    )
    ProjectConfig(
        provider="claude",
        library_paths=[],
        ai_hats_dir=".agent/ai-hats",
        active_role="maintainer",
        default_role="maintainer",
    ).save(project / PROJECT_CONFIG)
    Assembler(project).init()

    payload = _audit_target(project, "maintainer")

    assert payload.plan is not None
    brought = {t.term: t.brought_by for t in payload.plan.trace if t.removed_by is None}
    assert brought["rules::env_rule_proxmox_infra"] == "overrides::add-proxmox"
    assert brought["ai-hats-framework"] == "maintainer"
