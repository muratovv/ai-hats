"""Emission (ADR-0035 D9): processing hands back the plan's composition half
(ADR-0036 D1) — identity, prompt, skills with their trees, hooks, trace."""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_hats_core.layout import ProjectLayout

from ai_hats.diagnostics import Diagnostic, Level
from ai_hats.processing import Root, compose
from ai_hats.processing.roots import candidate_roots
from ai_hats.surfaces.plan import (
    Capability,
    CompositionPlan,
    Hooks,
    TraceEntry,
    composition_record,
)
from tests._flat_library import write_root


@pytest.fixture
def layout(tmp_path: Path) -> ProjectLayout:
    project = tmp_path / "proj"
    (project / ".agent" / "ai-hats").mkdir(parents=True)
    return ProjectLayout(root=project, base=project / ".agent" / "ai-hats")


@pytest.fixture
def root(tmp_path: Path) -> Path:
    return write_root(tmp_path / "lib")


def test_a_flat_layer_without_experimental_composes(layout: ProjectLayout, tmp_path: Path):
    """A shipped layer that already holds the flat form is the root. No experimental/ copy."""
    builtin = tmp_path / "shipped"
    layer = write_root(builtin / "core")
    roots = candidate_roots([layer], builtin_root=builtin)
    assert [root.path for root in roots] == [layer]
    plan = compose("alpha", roots, layout=layout, diagnostics=[])
    assert plan.identity == "alpha"
    assert plan.dsl == "re"


def test_a_candidate_plan_names_the_re_marker(root: Path, layout: ProjectLayout):
    """The record and the child both read the marker off the plan; a bare name cannot say it."""
    plan = compose("alpha", [Root(root)], layout=layout, diagnostics=[])

    assert plan.dsl == "re"
    assert composition_record(plan)["dsl"] == "re"


def test_the_sample_role_yields_a_plan(root: Path, layout: ProjectLayout):
    diagnostics: list[Diagnostic] = []
    plan = compose("alpha", [Root(root)], layout=layout, diagnostics=diagnostics)
    assert isinstance(plan, CompositionPlan)
    assert plan.identity == "alpha"
    assert [(b.name, [m.name for m in b.members]) for b in plan.prompt.blocks] == [
        (None, ["alpha::prompt", "shared::prompt"]),
        ("PRIORITIES", ["alpha::priorities"]),
        ("RULES", ["rules::rule-one"]),
    ]
    assert plan.prompt.text.startswith(
        "ALPHA\n\n\nSHARED\n\n\n## PRIORITIES\n1. Speed\n\n## RULES\n"
    )
    (tool,) = plan.skills
    assert tool.name == "skills::tool"
    assert tool.path == (root / "skills" / "tool").resolve()
    assert tool.document is not None and tool.document.startswith("---\nname: tool")
    assert tool.on_path == ("scripts",)
    assert plan.hooks == Hooks(runtime=(), external=())
    assert plan.trace == (
        TraceEntry("alpha", "alpha", None),
        TraceEntry("shared", "alpha", None),
        TraceEntry("alpha::prompt", "alpha", None),
        TraceEntry("alpha::priorities", "alpha", None),
        TraceEntry("shared::prompt", "shared", None),
        TraceEntry("rules::rule-one", "shared", None),
        TraceEntry("skills::tool", "shared", None),
    )
    assert [d.text for d in diagnostics if "README" not in str(d.where)] == []
    assert composition_record(plan)["identity"] == "alpha", "the record projects the value"


def test_the_identity_is_the_canonical_expression(root: Path, layout: ProjectLayout):
    plan = compose("  alpha   +   bare ", [Root(root)], layout=layout, diagnostics=[])
    assert plan.identity == "alpha + bare"
    assert [m.name for m in plan.prompt.blocks[0].members] == [
        "alpha::prompt",
        "shared::prompt",
        "bare::prompt",
    ]


def test_placeholders_are_expanded_for_the_layout(root: Path, layout: ProjectLayout):
    (root / "bare" / "prompt.md").write_text(
        "---\nschema_version: 1\ntype: prompt\nblock: body\n---\nsee <ai_hats_dir>/x and <project_dir>\n"
    )
    (root / "skills" / "tool" / "SKILL.md").write_text(
        "---\nname: tool\nai_hats:\n  schema_version: 1\n  type: skill\n---\nread <ai_hats_dir>/tracker\n"
    )
    plan = compose("bare + tool", [Root(root)], layout=layout, diagnostics=[])
    assert plan.prompt.text == f"see .agent/ai-hats/x and {layout.root.resolve().as_posix()}\n"
    assert plan.skills[0].document.endswith("read .agent/ai-hats/tracker\n")


def test_a_hook_term_reaches_the_plan(root: Path, layout: ProjectLayout):
    script = root / "skills" / "tool" / "scripts" / "run.sh"
    script.chmod(0o755)
    (root / "gate.yaml").write_text(
        "schema_version: 1\ntype: hook\nkind: git\nat: pre-push\nrun: skills/tool/scripts/run.sh\n"
    )
    plan = compose("alpha + gate", [Root(root)], layout=layout, diagnostics=[])
    (git,) = [hook for hook in plan.hooks.external if hook.app == "git"]
    assert git.at == "pre-push"
    assert git.run is not None and git.run.path == script.resolve()


def test_two_roots_compose_last_wins(root: Path, layout: ProjectLayout, tmp_path: Path):
    upper = write_root(
        tmp_path / "upper",
        {"alpha.yaml": "schema_version: 1\ntype: composite\nexpr: alpha - tool + bare\n"},
    )
    plan = compose("alpha", [Root(root), Root(upper)], layout=layout, diagnostics=[])
    assert plan.skills == ()
    assert [m.name for m in plan.prompt.blocks[0].members] == [
        "alpha::prompt",
        "shared::prompt",
        "bare::prompt",
    ]
    assert TraceEntry("skills::tool", "shared", removed_by="alpha") in plan.trace


def test_a_capability_term_reaches_the_plan_record_digest_and_library(
    root: Path, layout: ProjectLayout
):
    cap_file = root / "surfaces" / "grok" / "bundled-skills.yaml"
    cap_file.parent.mkdir(parents=True)
    cap_file.write_text("schema_version: 1\ntype: capability\nsurface: grok\nkey: bundled_skills\n")
    (root / "surfaces" / "grok.yaml").write_text(
        "schema_version: 1\ntype: composite\nexpr: surfaces::grok::bundled-skills\n"
    )

    base = compose("alpha", [Root(root)], layout=layout, diagnostics=[])
    assert base.capabilities == ()
    assert composition_record(base)["capabilities"] == []

    enabled = compose("alpha + surfaces::grok", [Root(root)], layout=layout, diagnostics=[])
    expected = Capability(
        name="surfaces::grok::bundled-skills", surface="grok", key="bundled_skills"
    )
    assert enabled.capabilities == (expected,)
    assert enabled.digest != base.digest
    assert composition_record(enabled)["capabilities"] == [
        {"name": "surfaces::grok::bundled-skills", "surface": "grok", "key": "bundled_skills"}
    ]
    assert any(a.relpath == "surfaces/grok/bundled-skills.yaml" for a in enabled.library)

    removed = compose(
        "alpha + surfaces::grok - surfaces::grok::bundled-skills",
        [Root(root)],
        layout=layout,
        diagnostics=[],
    )
    assert removed.capabilities == ()
    assert (
        TraceEntry(
            "surfaces::grok::bundled-skills",
            "surfaces::grok",
            removed_by="alpha + surfaces::grok - surfaces::grok::bundled-skills",
        )
        in removed.trace
    )


def test_duplicate_capability_surface_and_key_keeps_first_and_warns(
    root: Path, layout: ProjectLayout
):
    (root / "surfaces" / "grok").mkdir(parents=True)
    (root / "surfaces" / "grok" / "first.yaml").write_text(
        "schema_version: 1\ntype: capability\nsurface: grok\nkey: bundled_skills\n"
    )
    (root / "surfaces" / "grok" / "second.yaml").write_text(
        "schema_version: 1\ntype: capability\nsurface: grok\nkey: bundled_skills\n"
    )
    diagnostics: list[Diagnostic] = []
    plan = compose(
        "alpha + surfaces::grok::first + surfaces::grok::second",
        [Root(root)],
        layout=layout,
        diagnostics=diagnostics,
    )
    assert plan.capabilities == (
        Capability(name="surfaces::grok::first", surface="grok", key="bundled_skills"),
    )
    warns = [d for d in diagnostics if d.level is Level.WARN and "duplicate capability" in d.text]
    assert len(warns) == 1
    assert "surfaces::grok::first" in warns[0].text
    assert "surfaces::grok::second" in warns[0].text


def test_builtin_core_catalog_lists_grok_capability_and_umbrella_trait():
    from ai_hats.paths import builtin_library_root
    from ai_hats.processing.catalog import CapabilityEntry, list_capabilities, list_traits

    core_root = [Root(builtin_library_root() / "core")]
    caps = list_capabilities(core_root)
    assert any(
        c.name == "surfaces::grok::bundled-skills"
        and c.surface == "grok"
        and c.key == "bundled_skills"
        and c.summary
        for c in caps
    )
    assert all(isinstance(c, CapabilityEntry) for c in caps)
    assert "surfaces::grok" in list_traits(core_root)
