"""The plan path for tests that drive a surface's planner: plan → apply (ADR-0036)."""

from __future__ import annotations

import hashlib
from pathlib import Path

from ai_hats_core.layout import ProjectLayout

from ai_hats.fs_digest import dir_digest
from ai_hats.placeholders import expand_fsm_edges_token, expand_path_placeholders
from ai_hats.processing.catalog import read_rule_body
from ai_hats.session_artifacts import RunMode, SessionPolicy
from ai_hats.session_plan import plan_session, probe_host
from ai_hats.surfaces import HookEvent, Surface, apply
from ai_hats.surfaces.plan import (
    CompositionPlan,
    Executable,
    ExternalHook,
    Hooks,
    LaunchFlags,
    MaterializationPlan,
    OnError,
    Prompt,
    PromptBlock,
    PromptMember,
    RuntimeHook,
    Skill,
)

_ON_PATH = ("scripts", "bin")


def _file_digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "0" * 64


def skill_of(
    skill_dir: Path, *, layout: ProjectLayout | None = None, name: str | None = None
) -> Skill:
    """A composed skill over a tree on disk — SKILL.md expanded when ``layout`` is given."""
    source = skill_dir / "SKILL.md"
    if not source.is_file():
        document = None
    elif layout is not None:
        document = expand_fsm_edges_token(
            expand_path_placeholders(source.read_text(), layout), layout
        )
    else:
        document = source.read_text()
    return Skill(
        name=f"skills::{name or skill_dir.name}",
        path=skill_dir.resolve(),
        content_digest=dir_digest(skill_dir),
        document=document,
        on_path=tuple(d for d in _ON_PATH if (skill_dir / d).is_dir()),
    )


def composition_of(
    result, *, layout: ProjectLayout, resolver=None, identity=None
) -> CompositionPlan:
    """Build a synthetic ``CompositionPlan`` from a ``CompositionResult`` fixture."""
    del resolver
    ident = identity or result.name
    blocks: list[PromptBlock] = []
    if result.priorities:
        numbered = "\n".join(f"{i + 1}. {p}" for i, p in enumerate(result.priorities))
        blocks.append(
            PromptBlock("PRIORITIES", (PromptMember(f"{ident}::priorities", numbered, None),))
        )
    if result.merged_injection:
        text = expand_path_placeholders(result.merged_injection, layout)
        blocks.append(PromptBlock(None, (PromptMember(f"{ident}::prompt", text, None),)))
    rule_members = []
    for r in result.rules:
        body = read_rule_body(r.source_path) if r.source_path else r.injection
        if body:
            text = expand_path_placeholders(body, layout)
            rule_members.append(PromptMember(f"rules::{r.name}", text, r.name))
    if rule_members:
        blocks.append(PromptBlock("RULES", tuple(rule_members)))
    if not blocks:
        blocks.append(PromptBlock(None, (PromptMember(f"{ident}::prompt", "", None),)))

    skills = tuple(skill_of(s.source_path, layout=layout, name=s.name) for s in result.skills)

    from ai_hats.hook_collection import collect_runtime_hooks, resolve_skill_script

    runtime_hooks: list[RuntimeHook] = []
    for event_name, entries in collect_runtime_hooks(result).items():
        try:
            event = HookEvent(event_name)
        except ValueError:
            continue
        for skill_name, hook in entries:
            script = resolve_skill_script(result, skill_name, hook.script)
            if script is None:
                continue
            runtime_hooks.append(
                RuntimeHook(
                    at=event,
                    matcher=hook.matcher,
                    run=Executable(script.resolve(), _file_digest(script)),
                )
            )

    external_hooks: list[ExternalHook] = []
    for check in getattr(result, "checks", ()):
        for pt in check.at:
            external_hooks.append(
                ExternalHook(
                    app=check.app,
                    object=".".join(check.path) or None,
                    at=pt,
                    run=Executable(check.script_path.resolve(), _file_digest(check.script_path)),
                    on_error=OnError(check.on_error),
                    declared_by=check.declared_by,
                )
            )
    for point in getattr(result, "consent", ()):
        external_hooks.append(
            ExternalHook(
                app=point.app,
                object=".".join(point.path) or None,
                at=point.selector,
                run=None,
                on_error=None,
                declared_by=point.declared_by,
            )
        )

    return CompositionPlan(
        identity=ident,
        prompt=Prompt(tuple(blocks)),
        skills=skills,
        hooks=Hooks(tuple(runtime_hooks), tuple(external_hooks)),
        trace=(),
    )


def composition_with(identity: str, skills=(), *, prompt: str = "# r\n") -> CompositionPlan:
    """A composition of one prose member and the given skills — no hooks, no trace."""
    return CompositionPlan(
        identity=identity,
        prompt=Prompt((PromptBlock(None, (PromptMember(f"{identity}::prompt", prompt, None),)),)),
        skills=tuple(skills),
        hooks=Hooks((), ()),
        trace=(),
    )


def planned(
    surface: Surface,
    composition: CompositionPlan,
    *,
    layout: ProjectLayout,
    root: Path,
    run_mode: RunMode = RunMode.HITL,
    policy: SessionPolicy | None = None,
    middleware: bool = True,
) -> MaterializationPlan:
    given = dict(run_mode=run_mode, policy=policy or SessionPolicy(), root=root, layout=layout)
    host = probe_host(surface=surface)
    if not middleware:
        return surface.plan(composition, host=host, **given)
    return plan_session(composition, surface, host=host, **given)


def materialized(
    surface: Surface, composition: CompositionPlan, *, layout: ProjectLayout, root: Path, **kw
):
    plan = planned(surface, composition, layout=layout, root=root, **kw)
    apply(plan)
    return plan


def automate_prompt(
    surface: Surface,
    composition: CompositionPlan,
    *,
    layout: ProjectLayout,
    root: Path,
    task: str = "",
    ticket_id: str = "",
) -> str:
    from ai_hats.session_artifacts import assemble_brief

    plan = planned(surface, composition, layout=layout, root=root, run_mode=RunMode.AUTOMATE)
    brief = assemble_brief(layout, task=task, ticket_id=ticket_id)
    return surface.automate_launch(plan, flags(root, brief=brief), {}, layout=layout).prompt


def flags(root: Path, **overrides) -> LaunchFlags:
    given = dict(
        session_id=root.name,
        session_dir=root,
        trace_path="t",
        root_pid="1",
        provider_session_id="u",
    )
    given.update(overrides)
    return LaunchFlags(**given)
