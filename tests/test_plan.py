"""Invariants on the flat CompositionPlan (ADR-0036 D1, D5, D7)."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest

from ai_hats.composition_seam import build_preview_payload
from ai_hats.models import ProjectConfig
from ai_hats.paths import PROJECT_CONFIG
from ai_hats.surfaces import HookEvent
from ai_hats.surfaces.plan import (
    Executable,
    ExternalHook,
    OnError,
    Prompt,
    PromptBlock,
    PromptMember,
    RuntimeHook,
    TraceEntry,
    home_of,
)


def _flat_plan(tmp_path: Path):
    project = tmp_path / "flat-proj"
    project.mkdir()
    ProjectConfig(provider="claude", library_paths=[]).save(project / PROJECT_CONFIG)
    payload = build_preview_payload(project, role="dev-python + skills::claim-evidence-check")
    assert payload.plan is not None and payload.layout is not None
    return payload.layout, payload.plan


def test_prompt_blocks_carry_named_members_with_their_text(tmp_path: Path):
    _layout, plan = _flat_plan(tmp_path)
    blocks = {b.name: b for b in plan.prompt.blocks}
    assert "PRIORITIES" in blocks and "RULES" in blocks and None in blocks
    [priorities] = blocks["PRIORITIES"].members
    assert priorities.name == "dev-python::priorities"
    assert priorities.text.strip()
    prose = blocks[None].members
    assert "trait-agent::prompt" in [m.name for m in prose]
    backlog = next(m for m in blocks["RULES"].members if m.name == "rules::rule_backlog_discipline")
    assert backlog.heading == "rule_backlog_discipline"
    assert backlog.text.lstrip().startswith("# Backlog Discipline")


def test_a_named_block_may_appear_once_and_nameless_prose_anywhere():
    prose = PromptMember("x::prompt", "x", None)
    rule = PromptMember("rules::r", "R", "r")
    Prompt(
        (PromptBlock(None, (prose,)), PromptBlock("RULES", (rule,)), PromptBlock(None, (prose,)))
    )
    with pytest.raises(ValueError, match="twice"):
        Prompt(
            (
                PromptBlock("RULES", (rule,)),
                PromptBlock(None, (prose,)),
                PromptBlock("RULES", (rule,)),
            )
        )
    with pytest.raises(ValueError, match="no members"):
        PromptBlock("RULES", ())


def test_the_rendering_rule_matches_sections():
    prompt = Prompt(
        (
            PromptBlock("PRIORITIES", (PromptMember("r::priorities", "1. a\n2. b", None),)),
            PromptBlock(
                None, (PromptMember("t::prompt", "T", None), PromptMember("r::prompt", "R", None))
            ),
            PromptBlock(
                "RULES", (PromptMember("rules::x", "X\n", "x"), PromptMember("rules::y", "Y", "y"))
            ),
        )
    )
    assert (
        prompt.text == "## PRIORITIES\n1. a\n2. b\n\nT\n\nR\n\n## RULES\n\n### x\nX\n\n\n### y\nY\n"
    )


def test_skills_carry_full_names_paths_and_tree_digests(tmp_path: Path):
    from ai_hats.fs_digest import dir_digest

    _layout, plan = _flat_plan(tmp_path)
    hatrack = next(s for s in plan.skills if s.name == "skills::hatrack")
    assert hatrack.path.is_absolute()
    assert hatrack.content_digest == dir_digest(hatrack.path)
    elsewhere = dataclasses.replace(hatrack, path=Path("/elsewhere/hatrack"))
    assert elsewhere.digest != hatrack.digest, "one tree at two paths is two skills"


def test_a_skill_carries_its_document_as_the_agent_reads_it(tmp_path: Path):
    from ai_hats.placeholders import expand_fsm_edges_token, expand_path_placeholders

    layout, plan = _flat_plan(tmp_path)
    sample = next(
        s for s in plan.skills if "{{backlog_fsm_edges}}" in (s.path / "SKILL.md").read_text()
    )
    source = (sample.path / "SKILL.md").read_text()
    assert sample.document == expand_fsm_edges_token(
        expand_path_placeholders(source, layout), layout
    )
    assert "{{backlog_fsm_edges}}" not in sample.document
    assert all(s.document is not None for s in plan.skills)


def test_a_skill_names_the_directories_the_agent_calls_by_name(tmp_path: Path):
    _layout, plan = _flat_plan(tmp_path)
    for skill in plan.skills:
        assert skill.on_path == tuple(d for d in ("scripts", "bin") if (skill.path / d).is_dir())
    assert any(skill.on_path for skill in plan.skills)


def test_runtime_hooks_are_the_rows_a_surface_wires(tmp_path: Path):
    _layout, plan = _flat_plan(tmp_path)
    guard = [h for h in plan.hooks.runtime if h.run.path.name == "safety_gate.py"]
    assert [(h.at, h.matcher) for h in guard] == [
        (HookEvent.PRE_TOOL_USE, "Bash|run_command|execute")
    ]
    assert guard[0].run.path.is_absolute() and len(guard[0].run.content_digest) == 64
    assert home_of(guard[0].run, plan.skills) is None
    bundle = guard[0].run.declaration_dir
    assert bundle is not None and bundle.name == "safety-guard"
    assert guard[0].run.path == bundle / "hooks" / "safety_gate.py"
    wt_gate = next(h for h in plan.hooks.runtime if h.run.path.name == "wt_gate.py")
    skill, _inside = home_of(wt_gate.run, plan.skills)
    assert skill.name == "skills::worktree-isolation"


def test_a_runtime_hook_binds_to_an_event_of_the_channel_not_to_a_spelling():
    run = Executable(Path("/lib/skills/g/hooks/g.py"), "ab" * 32)
    RuntimeHook(HookEvent.POST_TOOL_USE, "Edit", run)
    with pytest.raises(ValueError, match="HookEvent"):
        RuntimeHook("PreToolUse", "Edit", run)  # type: ignore[arg-type]


def _by_script(plan, script: str):
    matches = [
        hook
        for hook in plan.hooks.external
        if hook.run is not None and hook.run.path.name == script
    ]
    assert matches, script
    return matches[-1]


def test_external_hooks_carry_git_worktree_checks_and_consent_one_row_per_point(tmp_path: Path):
    repo_root = Path(__file__).resolve().parent.parent
    project = tmp_path / "repo-local-proj"
    project.mkdir()
    ProjectConfig(provider="claude", library_paths=[str(repo_root / "libraries")]).save(
        project / PROJECT_CONFIG
    )
    payload = build_preview_payload(project, role="maintainer")
    assert payload.plan is not None
    plan = payload.plan
    done = _by_script(plan, "done-gate.sh")
    assert (done.app, done.object, done.at) == ("rack", "tasks", "->done")
    assert (done.on_error, done.declared_by) == (OnError.REFUSE, "ai-hats-quality-gate")
    skill, inside = home_of(done.run, plan.skills)
    assert skill.name == "skills::quality-gate" and str(inside) == "hooks/done-gate.sh"
    merge = _by_script(plan, "merge-gate.sh")
    assert (merge.app, merge.object, merge.at) == ("wt", None, "pre-merge")
    assert merge.on_error is OnError.REFUSE
    push = _by_script(plan, "pre-push-e2e-master.sh")
    assert (push.app, push.object, push.at) == ("git", None, "pre-push")
    assert (push.on_error, push.declared_by) == (None, "ai-hats-quality-gate")
    create = _by_script(plan, "provision-venv.sh")
    assert (create.app, create.object, create.at) == ("wt", None, "create")
    assert create.declared_by == "ai-hats-quality-gate"
    consent = next(
        hook
        for hook in plan.hooks.external
        if (hook.app, hook.object, hook.at) == ("consent_gate", "rack.transition", "->done")
    )
    assert consent == ExternalHook(
        "consent_gate", "rack.transition", "->done", None, None, "trait-agent"
    )


def test_trace_attributes_each_term_to_its_bringer(tmp_path: Path):
    _layout, plan = _flat_plan(tmp_path)
    assert TraceEntry("rules::rule_backlog_discipline", "trait-agent", None) in plan.trace
    assert (
        TraceEntry("hooks::silent-fallback-gate::silent_fallback_gate", "dev::python", None)
        in plan.trace
    )
    assert TraceEntry("skills::silent-fallback-gate", "dev::python", None) not in plan.trace


def _optional(annotation: str) -> bool:
    return "| None" in annotation


def _walk(value, path: str, findings: list[str]) -> None:
    if dataclasses.is_dataclass(value):
        for field in dataclasses.fields(value):
            child = getattr(value, field.name)
            here = f"{path}.{field.name}"
            annotation = str(field.type)
            if _optional(annotation):
                if child is not None and child in ("", (), [], {}, 0):
                    findings.append(f"{here} = {child!r} where absence must be None")
            elif isinstance(child, str) and child == "":
                findings.append(f"{here} = '' on a required field")
            _walk(child, here, findings)
    elif isinstance(value, (tuple, list)):
        for i, item in enumerate(value):
            _walk(item, f"{path}[{i}]", findings)
    elif isinstance(value, dict):
        for key, item in value.items():
            _walk(item, f"{path}[{key!r}]", findings)


def test_every_absence_is_none_never_an_empty_value(tmp_path: Path):
    _layout, plan = _flat_plan(tmp_path)
    findings: list[str] = []
    _walk(plan, "plan", findings)
    assert findings == []


def test_the_plan_digest_folds_every_record_down_the_tree(tmp_path: Path):
    _layout, plan = _flat_plan(tmp_path)
    executable = plan.hooks.runtime[0].run
    other = dataclasses.replace(executable, content_digest="0" * 64)
    hooks = dataclasses.replace(
        plan.hooks,
        runtime=(dataclasses.replace(plan.hooks.runtime[0], run=other), *plan.hooks.runtime[1:]),
    )
    assert other.digest != executable.digest
    assert hooks.digest != plan.hooks.digest
    assert dataclasses.replace(plan, hooks=hooks).digest != plan.digest


def test_the_funnel_walk_finds_an_empty_string_posing_as_absence():
    findings: list[str] = []
    _walk(ExternalHook("consent_gate", "", "->done", None, None, "trait-agent"), "c", findings)
    assert findings == ["c.object = '' where absence must be None"]


def test_every_path_in_the_plan_is_absolute(tmp_path: Path):
    _layout, plan = _flat_plan(tmp_path)
    found: list[str] = []

    def walk(value, where):
        if isinstance(value, Path):
            if not value.is_absolute():
                found.append(f"{where} = {value}")
        elif dataclasses.is_dataclass(value):
            for f in dataclasses.fields(value):
                walk(getattr(value, f.name), f"{where}.{f.name}")
        elif isinstance(value, (tuple, list)):
            for i, item in enumerate(value):
                walk(item, f"{where}[{i}]")

    walk(plan, "plan")
    assert found == []
    with pytest.raises(ValueError):
        dataclasses.replace(plan.skills[0], path=Path("skills/relative"))
