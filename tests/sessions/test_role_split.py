"""HATS-381 — assert maintainer role + ai-hats-framework trait ship in the
library and carry the promoted MEMORY content.

HATS-433 removed the `personal-workflow` trait from the library — it now
lives in user-scope (`~/.ai-hats/traits/personal-workflow/`) and is layered
in via `ai-hats config customize <role> --add-trait personal-workflow
--global`. Tests for that trait's content moved to the user's own concern;
this file only asserts that the trait is NO LONGER present in the library.

These are static-shape assertions on the YAML configs and bundled SKILL.md /
rule.md bodies. No subprocess, no real bump. The E2E gate does not apply
(no CLI/shell/pip surface changes).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pytest
import yaml

from ai_hats.paths.constants import LIBRARY_LAYERS
from ai_hats.processing.expr import parse_expr

REPO_ROOT = Path(__file__).resolve().parents[2]
LIBRARY = REPO_ROOT / "packages" / "ai-hats-library" / "src" / "ai_hats_library"


@dataclass
class _FlatComp:
    traits: list[str] = field(default_factory=list)
    rules: list[str] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)
    apps: dict = field(default_factory=dict)


@dataclass
class _FlatComponent:
    name: str
    composition: _FlatComp
    injection: str


def _term_kind(term: str) -> str:
    rel = term.replace("::", "/")
    roots = [*(LIBRARY / layer for layer in LIBRARY_LAYERS), REPO_ROOT / "libraries"]
    for base in roots:
        if (base / "skills" / rel / "SKILL.md").is_file() or (base / rel / "SKILL.md").is_file():
            return "skill"
        if (base / "rules" / f"{rel}.md").is_file() or (base / f"{rel}.md").is_file():
            return "rule"
        if (base / f"{rel}.yaml").is_file():
            data = yaml.safe_load((base / f"{rel}.yaml").read_text(encoding="utf-8")) or {}
            if data.get("type") == "composite":
                return "trait"
    return "other"


#: Repo-local role(s) in `libraries/` that edit this repo and drive cards to `done`
#: (`behaviorist` receives `ai-hats-dev` via this repo's project override).
_GATED_ROLES = ("libraries/maintainer.yaml",)


def _read(rel: str) -> str:
    return (REPO_ROOT / rel).read_text()


def _load(rel: str) -> _FlatComponent:
    path = REPO_ROOT / rel
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    comp = _FlatComp()
    for term in parse_expr(str(data.get("expr") or "")).terms:
        if term.sign <= 0 or term.name.endswith(("::prompt", "::priorities")):
            continue
        kind = _term_kind(term.name)
        if kind == "trait":
            comp.traits.append(term.name)
        elif kind == "rule":
            comp.rules.append(term.name.removeprefix("rules::"))
        elif kind == "skill":
            comp.skills.append(term.name.removeprefix("skills::"))
    prompt_file = path.with_suffix("") / "prompt.md"
    injection = prompt_file.read_text(encoding="utf-8") if prompt_file.is_file() else ""
    return _FlatComponent(name=path.stem, composition=comp, injection=injection)


# --- New components exist ---------------------------------------------------


def test_maintainer_role_exists() -> None:
    role = _load("libraries/maintainer.yaml")
    assert role.name == "maintainer"


def test_ai_hats_framework_trait_exists() -> None:
    trait = _load("packages/ai-hats-library/src/ai_hats_library/core/ai-hats-framework.yaml")
    assert trait.name == "ai-hats-framework"


def test_personal_workflow_trait_removed_from_library() -> None:
    """HATS-433: trait migrated to user-scope; library copy must be gone."""
    assert not (LIBRARY / "usage/traits/personal-workflow").exists()


def test_layer_decision_is_not_a_component() -> None:
    """HATS-1834: the rule was deleted, not replaced by a skill.

    The criterion is already always-on in the ``ai-hats-framework`` injection;
    a component would have made a fourth copy of one four-line test.
    """
    assert not (LIBRARY / "core/rules/rule_core_vs_usage_split").exists()
    assert not (LIBRARY / "ai-hats-dev/skills/library-layer-split").exists()

    contributing = (REPO_ROOT / "CONTRIBUTING.md").read_text()
    for layer in ("**core**", "**usage**", "**libraries/**"):
        assert layer in contributing, f"CONTRIBUTING must name the {layer} layer"


@pytest.mark.parametrize(
    "skill_rel",
    [
        "packages/ai-hats-library/src/ai_hats_library/core/skills/design-minimalism/SKILL.md",
        "packages/ai-hats-library/src/ai_hats_library/core/skills/predictive-accounting/SKILL.md",
        "libraries/skills/doc-protocol/SKILL.md",
    ],
)
def test_new_skill_exists_with_frontmatter(skill_rel: str) -> None:
    body = _read(skill_rel)
    assert body.startswith("---\n"), "skill must start with YAML frontmatter"
    assert "name:" in body
    assert "description:" in body


# --- Maintainer composition (expected trait list) --------------------------


def test_maintainer_composition_has_expected_traits() -> None:
    role = _load("libraries/maintainer.yaml")
    # HATS-433: personal-workflow dropped — now layered via user-scope `--global`.
    expected = {
        "trait-base",
        "trait-agent",
        "trait-se-mindset",
        "skill-engineer",
        "ai-hats-dev",
        "ai-hats-framework",
        "dev::python",
        "dev::shell",
    }
    assert set(role.composition.traits) == expected


def test_maintainer_injection_has_role_header() -> None:
    role = _load("libraries/maintainer.yaml")
    assert "AI-HATS MAINTAINER" in role.injection


# --- shared repo discipline vs the maintainer's own crafts ------------------


@pytest.mark.parametrize(
    "needle",
    [
        # Delegated commit/ops pointers
        "git-mastery",
        "ai-hats-ops",
        "Glossary-first",
        # Architectural defaults (design preferences)
        "Strict typed contracts",
        "Immutable state",
        "Open registries",
        "Bash-composable",
    ],
)
def test_ai_hats_dev_injection_contains(needle: str) -> None:
    """Repo discipline every role editing this checkout needs."""
    trait = _load("libraries/ai-hats-dev.yaml")
    assert needle in trait.injection, f"missing in ai-hats-dev injection: {needle!r}"


def test_maintainer_role_injection_contains() -> None:
    """Release flow stays on the role. Diagrams moved to the skill a single
    role takes, which is not a trait."""
    role = _load("libraries/maintainer.yaml")
    assert "Release flow" in role.injection
    assert "Diagrams (d2)" not in role.injection
    assert "d2-diagrams" in role.composition.skills


@pytest.mark.parametrize(
    "needle",
    [
        "Diagrams (d2)",
        "Multiline labels",
        "Theme overrides",
        "Palette slot map",
        "_palette.d2",
        "Source Code Pro",
        "Single-quoted strings do NOT interpret escapes",
    ],
)
def test_d2_diagrams_skill_holds_the_craft(needle: str) -> None:
    text = (REPO_ROOT / "libraries/skills/d2-diagrams/SKILL.md").read_text()
    assert needle in text, needle


def test_moved_discipline_still_has_a_home() -> None:
    """The injection copies left. The homes they pointed at still say the thing."""
    doc = (REPO_ROOT / "libraries/skills/doc-protocol/SKILL.md").read_text()
    assert "Numbered-refs" in doc
    rule = (LIBRARY / "core/rules/rule_backlog_discipline.md").read_text()
    assert "agent-behaviour hypotheses" in rule.lower()
    gate = (REPO_ROOT / "libraries/skills/quality-gate/SKILL.md").read_text()
    assert "outside" in gate and "Python process" in gate


def test_shared_discipline_reaches_both_roles() -> None:
    """A trait nobody composes delivers nothing — the failure a file-level
    content test cannot see. Both roles that edit this repo must carry it."""
    for path in _GATED_ROLES:
        assert "ai-hats-dev" in _load(path).composition.traits, path
    override = _read("libraries/overrides/customize-behaviorist.yaml")
    assert "ai-hats-dev" in override


def test_repo_discipline_is_not_duplicated() -> None:
    """Moved, not copied: a section present in the shared trait AND in the
    maintainer injection would reach that role twice."""
    shared = _load("libraries/ai-hats-dev.yaml").injection
    specialties = _load("libraries/maintainer.yaml").injection
    for heading in ("### Branches, commits & repo ops", "### Architectural defaults"):
        assert heading in shared and heading not in specialties, heading
    assert "### E2E gate" not in shared and "### E2E gate" not in specialties
    assert "### Release flow" in specialties and "### Release flow" not in shared
    assert "### Diagrams (d2)" not in specialties and "### Diagrams (d2)" not in shared
    # the duplicated layer blurb is gone from both; `ai-hats-framework` owns it
    assert "### Library split" not in shared and "### Library split" not in specialties


def test_single_consumer_trait_was_folded_into_its_role() -> None:
    """`ai-hats-maintainer` had exactly one composer, so its content belongs in
    that role. A trait no second role would take only adds an indirection."""
    assert not (REPO_ROOT / "libraries/traits/ai-hats-maintainer").exists()
    role = _load("libraries/maintainer.yaml")
    assert "ai-hats-maintainer" not in role.composition.traits


def test_the_gate_carrier_reaches_both_roles() -> None:
    """Both roles editing this repo (`maintainer` directly, `behaviorist` via
    project override) carry `ai-hats-dev`, which bundles the card gates."""
    local_lib = REPO_ROOT / "libraries"
    assert not (local_lib / "ai-hats-gates.yaml").exists()
    for path in _GATED_ROLES:
        assert "ai-hats-dev" in _load(path).composition.traits, path
        assert not _load(path).composition.apps, (
            f"{path} kept its own apps block; the carrier trait is the one copy"
        )
    override = _read("libraries/overrides/customize-behaviorist.yaml")
    assert "ai-hats-dev" in override

    dev_terms = {
        t.name
        for t in parse_expr(
            str(yaml.safe_load((local_lib / "ai-hats-dev.yaml").read_text()).get("expr") or "")
        ).terms
        if t.sign > 0
    }
    assert "ai-hats-quality-gate" in dev_terms

    gate_terms = {
        t.name
        for t in parse_expr(
            str(
                yaml.safe_load((local_lib / "ai-hats-quality-gate.yaml").read_text()).get("expr")
                or ""
            )
        ).terms
        if t.sign > 0
    }
    assert {"review-gate-review", "done-gate-done", "merge-gate-pre-merge"} <= gate_terms

    hook_dir = local_lib / "hooks/quality-gate"
    rows = []
    for path in sorted(hook_dir.glob("*.yaml")):
        data = yaml.safe_load(path.read_text()) or {}
        if data.get("kind") == "workflow":
            rows.append(data)
    assert sorted(Path(r["run"]).name for r in rows) == sorted(
        ["review-gate.sh", "done-gate.sh", "merge-gate.sh"]
    )
    assert all(r["on_error"] == "refuse" for r in rows)


def test_ai_hats_dev_attaches_doc_protocol() -> None:
    """It followed its section: `### Documentation discipline` points at it."""
    trait = _load("libraries/ai-hats-dev.yaml")
    assert "doc-protocol" in trait.composition.skills


def test_e2e_gate_policy_folded_into_the_gate_skill() -> None:
    """HATS-1834: the rule was absorbed by the skill that enforces it."""
    trait = _load("libraries/ai-hats-dev.yaml")
    gate_carrier = _load("libraries/ai-hats-quality-gate.yaml")
    assert "dev_rule_e2e_gate" not in trait.composition.rules
    assert not (LIBRARY / "core/rules/dev_rule_e2e_gate").exists()

    gate = (REPO_ROOT / "libraries/skills/quality-gate/SKILL.md").read_text()
    assert "tests/e2e/" in gate and "@pytest.mark.integration" in gate
    # The always-on notice is the skill description. The injection no longer repeats it.
    assert "When a change owes an e2e test" in gate
    assert "quality-gate" in gate_carrier.composition.skills
    assert "ai-hats-quality-gate" in trait.composition.traits
    assert "### E2E gate" not in trait.injection


# --- ai-hats-framework trait — injection only, no component behind it --------


def test_the_layer_split_is_carried_by_no_component() -> None:
    """HATS-510 (B) then HATS-1834: ``ai-hats-framework`` keeps the
    framework-awareness *injection* and carries no formal constraint. Neither
    does anything else — the criterion is four lines of always-on injection, so
    a rule or a skill behind it would only be a second copy."""
    framework = _load("packages/ai-hats-library/src/ai_hats_library/core/ai-hats-framework.yaml")
    assert framework.composition.rules == []
    assert framework.composition.skills == []

    maintainer = _load("libraries/maintainer.yaml")
    for carrier in ("rule_core_vs_usage_split", "library-layer-split"):
        assert carrier not in maintainer.composition.rules
        assert carrier not in maintainer.composition.skills


def test_ai_hats_framework_injection_mentions_layered_library() -> None:
    trait = _load("packages/ai-hats-library/src/ai_hats_library/core/ai-hats-framework.yaml")
    inj = trait.injection
    # HATS-1629: assert the layering, not a path spelling — pinning the literal
    # is what let a retired path survive here. HATS-1834: and no source path at
    # all, since a consumer's library lives in site-packages, not the checkout.
    for layer in ("`core/`", "`usage/`", "`libraries/`"):
        assert layer in inj, f"injection must name the {layer} layer"
    assert "universal" in inj.lower()
    assert "packages/ai-hats-library" not in inj


# --- personal-workflow trait — content lives in user-scope (HATS-433) -----
# Removed: `test_personal_workflow_has_plan_iteration_content` and
# `test_personal_workflow_marked_temporary`. The trait is no longer in the
# library — it migrated to `~/.ai-hats/traits/personal-workflow/` and is
# activated per-user via the `--global` overlay. The TEMPORARY marker that
# pointed at "remove when user-skill-install lands" is now satisfied
# (HATS-421 shipped the user-skill-install mechanism).


# --- Existing-trait wiring (skill attachments) -----------------------------


def test_trait_agent_attaches_design_minimalism() -> None:
    trait = _load("packages/ai-hats-library/src/ai_hats_library/core/trait-agent.yaml")
    assert "design-minimalism" in trait.composition.skills


def test_trait_se_mindset_attaches_predictive_accounting() -> None:
    trait = _load("packages/ai-hats-library/src/ai_hats_library/usage/trait-se-mindset.yaml")
    assert "predictive-accounting" in trait.composition.skills


# --- Initial-wizard wiring -------------------------------------------------


def test_initial_wizard_omits_framework_layer_blurb() -> None:
    """HATS-2181: initial-wizard only onboards a project; it does not need
    ai-hats-framework's layer-authoring prompt."""
    role = _load("packages/ai-hats-library/src/ai_hats_library/core/initial-wizard.yaml")
    assert "ai-hats-framework" not in role.composition.traits


# --- Rule extensions (existing rules, new content) -------------------------


def test_rule_backlog_discipline_has_hyp_vs_technical_risk() -> None:
    body = _read(
        "packages/ai-hats-library/src/ai_hats_library/core/rules/rule_backlog_discipline.md"
    )
    assert "HYP / PROP" in body
    assert "agent-behaviour" in body.lower() or "agent-behavior" in body.lower()


def test_scope_guard_has_skeleton_signal_bullet() -> None:
    body = _read("packages/ai-hats-library/src/ai_hats_library/core/skills/scope-guard/SKILL.md")
    assert "skeleton" in body.lower()
    assert "infrastructure" in body.lower() or "minimum viable" in body.lower()


# --- Docs ------------------------------------------------------------------


def test_glossary_has_reflect_role_mapping_table() -> None:
    body = _read("docs/glossary.md")
    # Compact table introduced by HATS-381 promoting reference_ai_hats_reflect_roles.
    assert "ai-hats reflect roles" in body
    assert "judge-auditor" in body
    assert "role-judge" in body


def test_contributing_has_maintainer_pointer() -> None:
    body = _read("CONTRIBUTING.md")
    # Pointer must be near the top so agents see it without scrolling.
    head = "\n".join(body.splitlines()[:20])
    assert "maintainer" in head.lower()
    assert "ai-hats config set -r maintainer" in head or "ai-hats config" in head


# --- HATS-392 — assistant split + dev-python role -------------------------


def test_assistant_has_expected_traits() -> None:
    """HATS-2181: dev::python and dev::shell detached so assistant stays a
    clean universal baseline distinct from dev-python."""
    role = _load("packages/ai-hats-library/src/ai_hats_library/usage/assistant.yaml")
    expected = {
        "trait-base",
        "trait-agent",
        "trait-se-mindset",
        "trait-researcher-mindset",
    }
    assert set(role.composition.traits) == expected


def test_assistant_drops_repo_specific_traits() -> None:
    role = _load("packages/ai-hats-library/src/ai_hats_library/usage/assistant.yaml")
    forbidden = {"skill-engineer", "ai-hats-maintainer"}
    assert not (forbidden & set(role.composition.traits))


def test_dev_python_role_exists() -> None:
    role = _load("packages/ai-hats-library/src/ai_hats_library/usage/dev-python.yaml")
    assert role.name == "dev-python"


def test_dev_python_composition() -> None:
    role = _load("packages/ai-hats-library/src/ai_hats_library/usage/dev-python.yaml")
    expected = {
        "trait-base",
        "trait-agent",
        "trait-se-mindset",
        "trait-researcher-mindset",
        "dev::python",
        "dev::shell",
    }
    assert set(role.composition.traits) == expected


def test_dev_python_is_clean_no_google_integration() -> None:
    """HATS-433: personal-workflow removed from library entirely — this
    test now only guards against integration::google leaking into the
    clean Python baseline (assistant has it; dev-python must not)."""
    role = _load("packages/ai-hats-library/src/ai_hats_library/usage/dev-python.yaml")
    assert "integration::google" not in role.composition.traits


def test_dev_python_injection_has_role_header() -> None:
    role = _load("packages/ai-hats-library/src/ai_hats_library/usage/dev-python.yaml")
    assert "PYTHON DEVELOPMENT ASSISTANT" in role.injection


def test_initial_wizard_recommends_dev_python_for_pyproject() -> None:
    body = _read("packages/ai-hats-library/src/ai_hats_library/core/initial-wizard/prompt.md")
    # Step 3 stack-detection mapping must route pyproject.toml to dev-python.
    assert "pyproject.toml" in body
    # The exact bullet that defines the mapping after HATS-392.
    assert "**dev-python**" in body


def test_initial_wizard_uses_live_role_catalog_placeholder() -> None:
    # HATS-625: the wizard no longer hand-maintains a role list (it drifted —
    # missed dev-web, role-curator, project roles). The Available-roles section
    # now injects the LIVE catalog via the <available_roles> placeholder,
    # expanded at prompt-build time. The "dev-python is surfaced" runtime
    # guarantee moved to tests/test_role_catalog.py.
    body = _read("packages/ai-hats-library/src/ai_hats_library/core/initial-wizard/prompt.md")
    assert "<available_roles>" in body, "wizard must inject the live role catalog"
    assert "## Available base roles" not in body, "the baked role list must be gone"


def test_initial_wizard_recommends_dev_python_for_setup_py() -> None:
    # Step 3 mapping must cover both pyproject.toml AND setup.py.
    body = _read("packages/ai-hats-library/src/ai_hats_library/core/initial-wizard/prompt.md")
    # Find the line that maps setup.py — must point to dev-python.
    lines = [ln for ln in body.splitlines() if "setup.py" in ln and "→" in ln]
    assert lines, "no setup.py mapping line found in initial-wizard"
    assert any("dev-python" in ln for ln in lines), (
        f"setup.py mapping does not target dev-python: {lines}"
    )


@pytest.mark.parametrize(
    "doc_rel",
    [
        "README.md",
        "docs/glossary.md",
        "docs/ARCHITECTURE.md",
        "docs/how-to-extend.md",
        "docs/how-to-configure.md",
    ],
)
def test_doc_catalog_mentions_dev_python(doc_rel: str) -> None:
    body = _read(doc_rel)
    assert "dev-python" in body, f"{doc_rel} must mention dev-python in its catalog/mapping"


# --- HATS-1909: the authoring craft is portable, and behaviorist can reach
# --- the top of the mechanism ladder it is told to prefer -------------------

BEHAVIORIST = "packages/ai-hats-library/src/ai_hats_library/usage/behaviorist.yaml"
SKILL_ENGINEER = "packages/ai-hats-library/src/ai_hats_library/usage/skill-engineer.yaml"
REPO_BEHAVIORIST_PROMPT = "libraries/ai-hats-behaviorist/prompt.md"
HYP_PROTOCOL = (
    "packages/ai-hats-library/src/ai_hats_library/usage/skills/"
    "library-change-hypothesis-protocol/SKILL.md"
)


def test_behaviorist_carries_the_gear_to_automate() -> None:
    """The ladder ranks automation above prose, and automation is a script.
    A role told to prefer hooks without the gear to write one can only reword."""
    traits = _load(BEHAVIORIST).composition.traits
    assert "dev::shell" in traits and "dev::python" in traits


def test_craft_entry_lives_in_the_shared_trait() -> None:
    """Moved, not copied: the trait owns the craft entry and points to
    composition-verification, so every role composing it gets them — and the
    role injection does not repeat them."""
    trait_inj = _load(SKILL_ENGINEER).injection
    assert "### Start from an observation" in trait_inj
    assert "composition-verification" in trait_inj
    assert "### Start from an observation" not in _load(BEHAVIORIST).injection


def test_verification_is_a_skill_not_an_inline_recipe() -> None:
    """A procedure with branches is a skill (loaded on trigger), not always-on
    prose duplicated per role."""
    assert "composition-verification" in _load(SKILL_ENGINEER).composition.skills
    repo_prompt = _read(REPO_BEHAVIORIST_PROMPT)
    assert "composition-verification" in repo_prompt
    assert "a.composer.compose(" not in repo_prompt


def test_hypothesis_protocol_reaches_any_project() -> None:
    """Filing the prediction is part of the craft, so it rides the trait — and
    its body must not name this repository, or consumers cannot follow it."""
    assert "library-change-hypothesis-protocol" in _load(SKILL_ENGINEER).composition.skills
    assert not (LIBRARY / "ai-hats-dev/role-curator.yaml").exists()
    body = _read(HYP_PROTOCOL)
    for repo_path in ("packages/ai-hats-library", "src/ai_hats/", "cli/maintenance.py"):
        assert repo_path not in body, repo_path


@pytest.mark.parametrize(
    "skill",
    ["prompt-authoring", "library-editing", "composition-verification", "agent-cli-guidelines"],
)
def test_the_authoring_chain_is_wired_to_the_trait(skill: str) -> None:
    """Decide (prose or machine), wire, verify — one skill each, all three
    riding the trait so any project composing it gets the whole chain."""
    assert skill in _load(SKILL_ENGINEER).composition.skills
    assert (LIBRARY / "usage" / "skills" / skill / "SKILL.md").is_file()


def test_behaviorist_names_the_chain_in_order() -> None:
    """A role that lists its skills out of order teaches the wrong sequence:
    verifying before deciding is how a reworded rule ships twice."""
    injection = _load(BEHAVIORIST).injection
    order = [
        injection.index(name)
        for name in (
            "prompt-authoring",
            "library-editing",
            "composition-verification",
            "library-change-hypothesis-protocol",
        )
    ]
    assert order == sorted(order), order


def test_project_quality_gate_arms_every_agent_role_and_only_them(tmp_path: Path) -> None:
    """The project override on trait-agent arms every agent role with
    ai-hats-quality-gate without bloating non-agent roles or duplicating hooks."""
    from collections import Counter

    from ai_hats.processing import Root, compose
    from ai_hats.processing.catalog import list_roles
    from ai_hats_core.layout import ProjectLayout
    from ai_hats.provenance import ComponentLayer

    roots = [
        Root(LIBRARY / "core", ComponentLayer.BUILT_IN),
        Root(LIBRARY / "usage", ComponentLayer.BUILT_IN),
        Root(REPO_ROOT / "libraries", ComponentLayer.PROJECT),
    ]
    roles = sorted(list_roles(roots))
    assert roles
    layout = ProjectLayout.at(tmp_path)

    armed, unarmed = [], []
    for role in roles:
        diags: list = []
        plan = compose(role, roots, layout=layout, diagnostics=diags)
        active_terms = {t.term for t in plan.trace if t.removed_by is None}
        has_agent = "trait-agent" in active_terms
        qg_hooks = [h for h in plan.hooks.external if h.declared_by == "ai-hats-quality-gate"]
        hook_sigs = [
            (h.app, h.object, h.at, str(h.run.path) if h.run else None) for h in plan.hooks.external
        ]
        assert not [k for k, n in Counter(hook_sigs).items() if n > 1], f"{role}: duplicate hooks"
        if has_agent:
            armed.append(role)
            assert "ai-hats-quality-gate" in active_terms, f"{role} missing ai-hats-quality-gate"
            assert {h.at for h in qg_hooks if h.app == "rack"} >= {"->review", "->done"}, role
        else:
            unarmed.append(role)
            assert "ai-hats-quality-gate" not in active_terms, f"{role} unexpectedly armed"
            assert not qg_hooks, role

    assert "dev-python" in armed and "maintainer" in armed and "behaviorist" in armed
    assert "judge" in unarmed and "session-reviewer" in unarmed
