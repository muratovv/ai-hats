"""The ``-re`` dispatch in the compose seam (HATS-1976 fork 2): the preview
payload comes from processing over ``experimental/`` and carries no composer
value; everything right of the plan is the path the reference takes."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ai_hats.composition_seam import (
    build_composition_payload,
    build_preview_payload,
    compose_for_carry,
    compose_for_checks,
)
from ai_hats.models import ProjectConfig
from ai_hats.paths import PROJECT_CONFIG
from ai_hats.processing import ProcessingError
from ai_hats.session_artifacts import RunMode
from ai_hats.session_plan import preview
from tests._flat_library import write_root


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A project whose local ``libraries/experimental/`` is the sample root."""
    proj = tmp_path / "proj"
    proj.mkdir()
    ProjectConfig(provider="claude", library_paths=[]).save(proj / PROJECT_CONFIG)
    write_root(proj / "libraries" / "experimental")
    return proj


def test_the_candidate_payload_carries_the_plan_and_no_composer_value(project: Path):
    payload = build_preview_payload(project, role="alpha + bare", experimental=True)
    assert payload.result is None
    assert payload.plan is not None
    assert payload.plan.identity == "alpha + bare"
    assert payload.effective_role == "alpha"
    assert payload.role_expression == "alpha + bare"
    assert payload.provider.name == "claude"
    assert payload.layout is not None and payload.layout.root == project
    assert [m.name for b in payload.plan.prompt.blocks for m in b.members] == [
        "alpha::prompt",
        "shared::prompt",
        "bare::prompt",
        "alpha::priorities",
        "rules::rule-one",
    ]
    assert [d.text for d in payload.diagnostics if "README" not in str(d.where)] == []


def test_the_launch_payload_is_the_candidate_plan_and_leaves_the_config(project: Path):
    """A session from an expression must not persist that expression as the project's role."""
    before = (project / PROJECT_CONFIG).read_text()
    payload = build_composition_payload(
        project,
        role_override="  alpha   +   bare ",
        provider_name="claude",
        interactive=True,
        experimental=True,
    )

    assert payload.result is None
    assert payload.plan is not None
    assert payload.plan.identity == "alpha + bare"
    assert payload.plan.dsl == "re"
    assert payload.plan.hooks.runtime == () and payload.plan.hooks.external == ()
    assert payload.effective_role == "alpha"
    assert payload.role_expression == "alpha + bare"
    assert payload.session_factory is not None
    assert payload.audit_writer_factory is not None
    assert payload.transcript_resolver is not None
    assert (project / PROJECT_CONFIG).read_text() == before


def test_an_empty_candidate_says_so_and_one_hook_does_not():
    from types import SimpleNamespace

    from ai_hats.startup_notices import candidate_session_notice

    empty = SimpleNamespace(runtime=(), external=())
    notice = candidate_session_notice("re", empty)
    assert notice is not None and notice.level == "note"
    assert notice.text == "candidate session: 0 hooks, 0 consent points"
    hooked = SimpleNamespace(runtime=(), external=(object(),))
    assert candidate_session_notice("re", hooked) is None
    assert candidate_session_notice("", empty) is None


def test_a_git_hook_in_the_plan_arms_the_gate_and_the_tripwire_stays(project: Path):
    """One external git row becomes one gate. Asking for a CompositionResult still refuses."""
    root = project / "libraries" / "experimental"
    script = root / "skills" / "tool" / "scripts" / "run.sh"
    script.chmod(0o755)
    (root / "gate.yaml").write_text(
        "schema_version: 1\ntype: hook\nkind: git\nat: pre-push\nrun: skills/tool/scripts/run.sh\n"
    )
    (root / "gated.yaml").write_text("schema_version: 1\ntype: composite\nexpr: gate\n")
    from ai_hats.composition_seam import armed_plan
    from ai_hats.githooks_resolve import resolve_git_gates_from_plan

    plan = armed_plan(project, "gated")
    assert plan is not None
    resolution = resolve_git_gates_from_plan(plan, "pre-push")
    assert [gate.path for gate in resolution.gates] == [script.resolve()]
    assert resolution.refusals == ()
    with pytest.raises(RuntimeError, match="cannot arm"):
        compose_for_checks(project, "gated", dsl="re")
    with pytest.raises(RuntimeError, match="cannot arm"):
        compose_for_carry(project, "gated", dsl="re")
    assert armed_plan(project, "alpha + bare") is None


def test_a_git_hook_inside_a_linked_worktree_is_refused(project: Path):
    """The candidate plan's git rows answer to the same root rule as workflow checks."""
    root = project / "libraries" / "experimental"
    script = root / "skills" / "tool" / "scripts" / "run.sh"
    script.chmod(0o755)
    (root / "gate.yaml").write_text(
        "schema_version: 1\ntype: hook\nkind: git\nat: pre-push\nrun: skills/tool/scripts/run.sh\n"
    )
    (root / "gated.yaml").write_text("schema_version: 1\ntype: composite\nexpr: gate\n")
    (project / ".git").write_text("gitdir: /repo/.git/worktrees/task-1\n")
    from ai_hats.check_resolve import CheckResolutionError
    from ai_hats.composition_seam import armed_plan
    from ai_hats.githooks_resolve import resolve_git_gates_from_plan

    plan = armed_plan(project, "gated")
    assert plan is not None
    with pytest.raises(CheckResolutionError, match="linked worktree") as exc_info:
        resolve_git_gates_from_plan(plan, "pre-push")
    assert str(project) in str(exc_info.value)


def test_armed_gates_resolve_to_main_when_cwd_is_a_linked_worktree(tmp_path, monkeypatch):
    """project_dir is main. The committing cwd is a linked worktree. Gates run from main."""
    main = tmp_path / "main"
    wt = tmp_path / "wt"
    main_script = _monorepo_gate(main)
    wt_script = _monorepo_gate(wt)
    (main / ".git" / "worktrees" / wt.name).mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / wt.name}\n")
    ProjectConfig(provider="claude", library_paths=[]).save(main / PROJECT_CONFIG)
    monkeypatch.delenv("AI_HATS_LIBRARY_ROOT", raising=False)
    from ai_hats.composition_seam import armed_plan, build_preview_payload
    from ai_hats.githooks_resolve import resolve_git_gates_from_plan

    plan = armed_plan(main, "gated")
    assert plan is not None
    resolution = resolve_git_gates_from_plan(plan, "pre-push")

    assert resolution.refusals == ()
    assert [gate.path for gate in resolution.gates] == [main_script]
    preview = build_preview_payload(main, role="gated", experimental=True, cwd=wt)
    assert preview.plan is not None
    assert [hook.run.path.resolve() for hook in preview.plan.hooks.external if hook.run] == [
        wt_script
    ]


def _monorepo_gate(repo: Path) -> Path:
    lib = repo / "packages" / "ai-hats-library" / "src" / "ai_hats_library"
    for layer in ("core", "usage"):
        (lib / layer).mkdir(parents=True)
    (lib / "core" / "pipelines").mkdir()
    root = lib / "experimental" / "core"
    script = root / "skills" / "tool" / "scripts" / "run.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/usr/bin/env bash\nexit 0\n")
    script.chmod(0o755)
    (root / "gate.yaml").write_text(
        "schema_version: 1\ntype: hook\nkind: git\nat: pre-push\nrun: skills/tool/scripts/run.sh\n"
    )
    (root / "gated.yaml").write_text("schema_version: 1\ntype: composite\nexpr: gate\n")
    return script.resolve()


def test_the_marker_keeps_the_channels_off_the_composer(project: Path):
    """Under re the expression is a plan. Under the empty marker it is a role name, and this one is not."""
    assert compose_for_checks(project, "alpha + bare", dsl="re") is None
    assert compose_for_carry(project, "alpha + bare", dsl="re") is None
    with pytest.raises(Exception, match="not a known trait"):
        compose_for_checks(project, "alpha + bare", dsl="")


def test_a_candidate_gate_does_not_need_a_configured_provider(project: Path):
    """A -p launch stores no provider in the config; the child's gate must still read the plan."""
    bare = project.parent / "no-provider"
    bare.mkdir()
    ProjectConfig(provider="", library_paths=[]).save(bare / PROJECT_CONFIG)
    write_root(bare / "libraries" / "experimental")

    assert compose_for_checks(bare, "alpha + bare", dsl="re") is None
    assert compose_for_carry(bare, "alpha + bare", dsl="re") is None


def test_startup_checks_ask_the_dispatcher_the_child_asks(project: Path):
    """Returning payload.result can never refuse: a candidate session has no composer value."""
    import dataclasses

    from ai_hats.composition_seam import startup_compose

    payload = build_composition_payload(
        project, role_override="alpha + bare", provider_name="claude", experimental=True
    )
    assert startup_compose(payload)(project) is None
    with pytest.raises(ProcessingError, match="unknown name 'nope'"):
        startup_compose(dataclasses.replace(payload, role_expression="nope"))(project)
    reference = dataclasses.replace(payload, plan=dataclasses.replace(payload.plan, dsl=None))
    assert startup_compose(reference)(project) is payload.result


def test_a_candidate_session_is_priced_from_its_plan(project: Path):
    from ai_hats.costs import analyze_plan

    payload = build_composition_payload(
        project, role_override="alpha + bare", provider_name="claude", experimental=True
    )
    priced = payload.static_cost_analyzer("alpha + bare")
    assert priced["total_tokens"] == analyze_plan(payload.plan, exact=False).total_tokens
    assert priced["role"] == "alpha + bare"


def test_the_candidate_needs_an_expression(project: Path):
    with pytest.raises(ProcessingError, match="needs an expression"):
        build_preview_payload(project, role=None, experimental=True)


def test_machine_active_comes_from_the_project_layout(project: Path, monkeypatch):
    """The machine file lives where the project says, not under a fixed folder."""
    base = project / "custom-base"
    base.mkdir()
    (base / "local.yaml").write_text("active: bare\n")
    monkeypatch.delenv("AI_HATS_PROJECT_DIR", raising=False)
    monkeypatch.setenv("AI_HATS_DIR", str(base))

    payload = build_preview_payload(project, role=None, experimental=True)

    assert payload.plan.identity == "bare"


def test_a_silent_candidate_uses_the_project_role(project: Path):
    """With no expression the configured project role is the expression."""
    cfg = ProjectConfig.from_yaml(project / PROJECT_CONFIG)
    cfg.default_role = "alpha"
    cfg.active_role = "bare"
    cfg.save(project / PROJECT_CONFIG)

    payload = build_preview_payload(project, role=None, experimental=True)

    assert payload.plan.identity == "bare"


def test_a_shipped_layer_without_experimental_still_composes(tmp_path: Path, monkeypatch):
    proj = tmp_path / "bare"
    proj.mkdir()
    ProjectConfig(provider="claude", library_paths=[]).save(proj / PROJECT_CONFIG)
    builtin = tmp_path / "builtin"
    (builtin / "core" / "pipelines").mkdir(parents=True)
    (builtin / "core" / "alpha.yaml").write_text(
        "schema_version: 1\ntype: composite\nexpr: alpha::prompt\n"
    )
    (builtin / "core" / "alpha").mkdir()
    (builtin / "core" / "alpha" / "prompt.md").write_text(
        "---\nschema_version: 1\ntype: prompt\nblock: body\n---\nALPHA\n"
    )
    (builtin / "usage").mkdir()
    monkeypatch.setenv("AI_HATS_LIBRARY_ROOT", str(builtin))
    payload = build_preview_payload(proj, role="alpha", experimental=True)
    assert payload.plan is not None and payload.plan.identity == "alpha"


def test_a_processing_refusal_surfaces_as_is(project: Path):
    with pytest.raises(ProcessingError, match="unknown name 'nope'"):
        build_preview_payload(project, role="alpha + nope", experimental=True)


def test_the_preview_projects_the_candidate_plan(project: Path):
    from ai_hats.assembler import Assembler

    shown = preview(
        Assembler(project).layout,
        role="alpha + bare",
        provider="claude",
        run_mode=RunMode.HITL,
        experimental=True,
    )
    assert shown.record["role"] == "alpha + bare"
    assert shown.record["composition"]["identity"] == "alpha + bare"
    assert shown.record["composition"]["hooks"] == {"runtime": [], "external": []}
    assert shown.record["consent"] == [] and shown.record["checks"] == []
    assert shown.prompt.startswith("<!-- AI-HATS:START -->\nALPHA\n"), "the surface's own frame"
    assert "BARE\n" in shown.prompt and "## PRIORITIES" in shown.prompt


def test_compose_role_reads_the_plan_when_there_is_no_composer_value(project: Path):
    from ai_hats.pipeline.steps.compose import ComposeRole

    payload = build_composition_payload(project, role_override="alpha", experimental=True)
    out = ComposeRole().run(composition=payload)
    assert out["system_prompt"].startswith("ALPHA\n")


def test_the_prompt_step_prices_a_payload_without_a_composer_value(project: Path):
    from ai_hats.pipeline.steps.materialize import MaterializeSystemPrompt

    payload = build_preview_payload(project, role="alpha", experimental=True)
    out = MaterializeSystemPrompt().run(composition=payload)
    assert out["system_prompt_text"].startswith("ALPHA\n")
    stats = out["composition_stats"]
    assert stats["role"] == "alpha" and stats["skill_count"] == 1
    assert stats["prompt_members"][0] == "alpha::prompt"


def _marker_skill(body: str) -> str:
    return (
        "---\nname: order-marker\ndescription: d\n"
        "ai_hats:\n  schema_version: 1\n  type: skill\n---\n" + body + "\n"
    )


def test_a_project_library_keeps_a_skill_a_user_root_also_defines(tmp_path: Path, monkeypatch):
    """``library.paths`` in the user config is a user root: it must not replace
    the same skill in ``<project>/libraries``."""
    home = tmp_path / "home"
    monkeypatch.setenv("AI_HATS_USER_HOME", str(home))
    user_lib = tmp_path / "user-lib"
    write_root(
        user_lib / "experimental",
        {
            "role.yaml": "schema_version: 1\ntype: composite\nexpr: order-marker\n",
            "skills/order-marker/SKILL.md": _marker_skill("USER SKILL"),
        },
    )
    (home / ".ai-hats").mkdir(parents=True)
    (home / ".ai-hats" / "config.yaml").write_text(f"library:\n  paths:\n    - {user_lib}\n")
    proj = tmp_path / "proj"
    proj.mkdir()
    ProjectConfig(provider="claude", library_paths=[]).save(proj / PROJECT_CONFIG)
    write_root(
        proj / "libraries" / "experimental",
        {
            "role.yaml": "schema_version: 1\ntype: composite\nexpr: order-marker\n",
            "skills/order-marker/SKILL.md": _marker_skill("PROJECT SKILL"),
        },
    )

    payload = build_preview_payload(proj, role="role", experimental=True)
    document = payload.plan.skills[0].document
    assert "PROJECT SKILL" in document
    assert "USER SKILL" not in document


def test_project_library_paths_do_not_replace_the_project_library(tmp_path: Path):
    """A root named in project ``library.paths`` ranks below ``<project>/libraries``."""
    configured = tmp_path / "configured"
    write_root(
        configured / "experimental",
        {
            "role.yaml": "schema_version: 1\ntype: composite\nexpr: order-marker\n",
            "skills/order-marker/SKILL.md": _marker_skill("CONFIGURED SKILL"),
        },
    )
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "ai-hats.yaml").write_text(
        "schema_version: 4\nai_hats_dir: .agent/ai-hats\nprovider: claude\n"
        "library_paths: []\n"
        "library:\n"
        f"  paths:\n    - {configured}\n"
    )
    write_root(
        proj / "libraries" / "experimental",
        {
            "role.yaml": "schema_version: 1\ntype: composite\nexpr: order-marker\n",
            "skills/order-marker/SKILL.md": _marker_skill("PROJECT SKILL"),
        },
    )

    payload = build_preview_payload(proj, role="role", experimental=True)
    document = payload.plan.skills[0].document
    assert "PROJECT SKILL" in document
    assert "CONFIGURED SKILL" not in document


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, capture_output=True, check=True)


def test_a_repointed_library_is_not_added_again_as_its_main_checkout(tmp_path: Path):
    """The new key names main; the chain already searched the worktree copy."""
    lib = tmp_path / "custom"
    lib.mkdir()
    _git(lib, "init")
    _git(lib, "config", "user.email", "t@t.co")
    _git(lib, "config", "user.name", "t")
    write_root(
        lib / "experimental",
        {
            "role.yaml": "schema_version: 1\ntype: composite\nexpr: order-marker\n",
            "skills/order-marker/SKILL.md": _marker_skill("MAIN SKILL"),
        },
    )
    _git(lib, "add", "experimental")
    _git(lib, "commit", "-m", "init", "--no-verify")
    wt = tmp_path / "custom-wt"
    _git(lib, "worktree", "add", str(wt))
    (wt / "experimental" / "skills" / "order-marker" / "SKILL.md").write_text(
        _marker_skill("WORKTREE SKILL")
    )
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "ai-hats.yaml").write_text(
        "schema_version: 4\nai_hats_dir: .agent/ai-hats\nprovider: claude\n"
        "library_paths:\n"
        f"  - {lib}\n"
        "library:\n"
        "  paths:\n"
        f"    - {lib}\n"
    )
    payload = build_preview_payload(proj, role="role", experimental=True, cwd=wt)
    document = payload.plan.skills[0].document
    assert "WORKTREE SKILL" in document
    assert "MAIN SKILL" not in document


def test_a_user_library_path_searches_the_worktree_it_was_repointed_to(tmp_path: Path, monkeypatch):
    """The new user key names main; composition reads the worktree copy."""
    lib = tmp_path / "custom"
    lib.mkdir()
    _git(lib, "init")
    _git(lib, "config", "user.email", "t@t.co")
    _git(lib, "config", "user.name", "t")
    write_root(
        lib / "experimental",
        {
            "role.yaml": "schema_version: 1\ntype: composite\nexpr: order-marker\n",
            "skills/order-marker/SKILL.md": _marker_skill("MAIN SKILL"),
        },
    )
    _git(lib, "add", "experimental")
    _git(lib, "commit", "-m", "init", "--no-verify")
    wt = tmp_path / "custom-wt"
    _git(lib, "worktree", "add", str(wt))
    (wt / "experimental" / "skills" / "order-marker" / "SKILL.md").write_text(
        _marker_skill("WORKTREE SKILL")
    )
    home = tmp_path / "home"
    monkeypatch.setenv("AI_HATS_USER_HOME", str(home))
    (home / ".ai-hats").mkdir(parents=True)
    (home / ".ai-hats" / "config.yaml").write_text(f"library:\n  paths:\n    - {lib}\n")
    proj = tmp_path / "proj"
    proj.mkdir()
    ProjectConfig(provider="claude", library_paths=[]).save(proj / PROJECT_CONFIG)
    payload = build_preview_payload(proj, role="role", experimental=True, cwd=wt)
    document = payload.plan.skills[0].document
    assert "WORKTREE SKILL" in document
    assert "MAIN SKILL" not in document


def test_a_named_checkout_reads_its_own_shipped_experimental(tmp_path: Path, monkeypatch):
    """Builtin layers follow the named checkout, not the process cwd."""
    monkeypatch.delenv("AI_HATS_LIBRARY_ROOT", raising=False)
    checkout = tmp_path / "checkout"
    lib = checkout / "packages" / "ai-hats-library" / "src" / "ai_hats_library"
    (lib / "core" / "pipelines").mkdir(parents=True)
    (lib / "usage").mkdir()
    experimental = lib / "experimental" / "core"
    experimental.mkdir(parents=True)
    (experimental / "role.yaml").write_text("schema_version: 1\ntype: composite\nexpr: marker\n")
    (experimental / "marker.md").write_text(
        "---\nschema_version: 1\ntype: prompt\nblock: body\n---\nWORKTREE MARKER\n"
    )
    proj = tmp_path / "proj"
    proj.mkdir()
    ProjectConfig(provider="claude", library_paths=[]).save(proj / PROJECT_CONFIG)
    payload = build_preview_payload(proj, role="role", experimental=True, cwd=checkout)
    assert payload.plan is not None
    assert "WORKTREE MARKER" in payload.plan.prompt.text


def test_migrated_home_does_not_double_apply_overlays_user_rules_or_dropins(
    tmp_path: Path, monkeypatch
):
    """P1 #4: after migrate_home leaves legacy files on disk, flat overrides do not duplicate them."""
    import sys

    from ai_hats.githooks_run import run_chain

    home = tmp_path / "home"
    user_root = home / ".ai-hats"
    user_root.mkdir(parents=True)
    (user_root / "customizations.yaml").write_text(
        "customizations:\n  alpha:\n    injection_append: UNIQUE_USER_NOTE\n"
    )
    monkeypatch.setenv("AI_HATS_USER_HOME", str(home))
    monkeypatch.setenv("HOME", str(home))

    script = Path(__file__).resolve().parent.parent / "scripts" / "migrate_experimental.py"
    subprocess.run(
        [
            sys.executable,
            str(script),
            "--home",
            str(user_root),
            "--out",
            str(user_root / "library"),
        ],
        check=True,
        capture_output=True,
        text=True,
    )

    proj = tmp_path / "proj"
    proj.mkdir()
    write_root(proj / "libraries")
    user_rules = proj / ".agent" / "ai-hats" / "user-rules"
    user_rules.mkdir(parents=True)
    (user_rules / "no-force.md").write_text("UNIQUE_PROJ_RULE\n")
    (proj / PROJECT_CONFIG).write_text(
        "schema_version: 4\nprovider: claude\nai_hats_dir: .agent/ai-hats\ndefault_role: alpha\n"
    )
    dropin_log = tmp_path / "dropin.log"
    dropin = proj / ".githooks" / "pre-commit.d" / "ping.sh"
    dropin.parent.mkdir(parents=True)
    dropin.write_text(f"#!/usr/bin/env bash\necho hit >> {dropin_log}\n")
    dropin.chmod(0o755)

    subprocess.run(
        [sys.executable, str(script), "--home", str(proj), "--out", str(proj / "libraries")],
        check=True,
        capture_output=True,
        text=True,
    )

    payload = build_preview_payload(proj, role="alpha")
    assert payload.plan is not None
    text = payload.plan.prompt.text
    assert text.count("UNIQUE_USER_NOTE") == 1
    assert text.count("UNIQUE_PROJ_RULE") == 1

    migrated_gate = proj / "libraries" / "hooks" / "dropin" / "pre-commit-ping.sh"
    assert migrated_gate.is_file()
    rc = run_chain(
        event="pre-commit",
        project_dir=proj,
        githooks_dir=proj / ".githooks",
        gates=[migrated_gate],
        journal=None,
        argv=[],
    )
    assert rc == 0
    assert dropin_log.read_text().splitlines() == ["hit"]


def test_refuse_unmigrated_catches_standalone_and_single_catalog_roots(tmp_path: Path):
    """P1 #5: unmigrated traits/ or rules/*/rule.md in standalone roots refuse at startup."""
    for rel, content in (
        ("traits/custom/config.yaml", "name: custom\n"),
        ("rules/my-rule/rule.md", "No force push.\n"),
    ):
        proj = tmp_path / rel.split("/")[0]
        proj.mkdir()
        ProjectConfig(provider="claude", library_paths=[]).save(proj / PROJECT_CONFIG)
        target = proj / "libraries" / rel
        target.parent.mkdir(parents=True)
        target.write_text(content)
        with pytest.raises(ProcessingError, match="old library catalog"):
            build_preview_payload(proj, role="assistant")


def test_role_name_handles_subtraction_expressions(project: Path):
    """P1 #5: _role_name extracts the base term even when '-' precedes any '+'."""
    from ai_hats.composition_seam import _role_name

    assert _role_name(project, "keeper - trait-base") == "keeper"
    assert _role_name(project, "keeper + dev::python - trait-base") == "keeper"


def test_hookless_flat_expression_does_not_fall_back_to_legacy_in_githooks_or_carry(
    project: Path, monkeypatch
):
    """P1 #6: armed_plan returning None on a valid flat expression returns 0 gates/carry without legacy fallback."""
    from ai_hats.cli.githooks_hook import main as githooks_main
    from ai_hats.session_identity import SessionIdentity
    from ai_hats.wt_effects import collect_carry_for_project

    assert collect_carry_for_project(project, "alpha + bare") == {}

    env = SessionIdentity(
        id="s1", role="alpha + bare", provider="claude", project_dir=project, session_dir=project
    ).to_env()
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    githooks_dir = project / ".githooks"
    githooks_dir.mkdir(exist_ok=True)
    rc = githooks_main(
        ["pre-commit", "--project-dir", str(project), "--githooks-dir", str(githooks_dir)]
    )
    assert rc == 0


def test_materialize_plan_extracts_priorities_and_avoids_skill_name_collisions(tmp_path: Path):
    """P2 #8: reflect _materialize_plan populates priorities and preserves skill namespaces."""
    import yaml

    from ai_hats.cli.reflect import _materialize_plan
    from ai_hats.surfaces.plan import (
        CompositionPlan,
        Hooks,
        Prompt,
        PromptBlock,
        PromptMember,
        Skill,
    )

    skill_a = tmp_path / "a"
    skill_b = tmp_path / "b"
    skill_a.mkdir()
    skill_b.mkdir()
    plan = CompositionPlan(
        identity="demo",
        prompt=Prompt(
            blocks=(
                PromptBlock(
                    name="PRIORITIES",
                    members=(
                        PromptMember(
                            name="demo::priorities",
                            text="1. Reliability\n2. Cleanliness\n",
                            heading=None,
                        ),
                    ),
                ),
            )
        ),
        skills=(
            Skill(name="skills::ns1::check", path=skill_a, content_digest="a", document="DOC A"),
            Skill(name="skills::ns2::check", path=skill_b, content_digest="b", document="DOC B"),
        ),
        hooks=Hooks(runtime=(), external=()),
        trace=(),
    )
    out = _materialize_plan(tmp_path / "out", plan, "demo")
    manifest = yaml.safe_load((out / "manifest.yaml").read_text())
    assert manifest["priorities"] == ["Reliability", "Cleanliness"]
    assert (out / "skills" / "ns1__check.md").read_text() == "DOC A"
    assert (out / "skills" / "ns2__check.md").read_text() == "DOC B"
