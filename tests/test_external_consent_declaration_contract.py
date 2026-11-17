"""Composition declares external command consent; tools do not consume it."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ai_hats.check_points import resolve_checks
from ai_hats.composer import _resolved_consent
from ai_hats.consent_wrapper import policy_of
from ai_hats.models import ComponentConfig, parse_app_bindings
from ai_hats.surfaces.plan import ExternalHook

_REPO_ROOT = Path(__file__).resolve().parent.parent
_LIBRARY = _REPO_ROOT / "packages" / "ai-hats-library" / "src" / "ai_hats_library"


def policy_from(points) -> dict[str, tuple[str, ...]]:
    """The composer's consent points as the plan's rows — the adapter's own
    shape — compiled by the one policy compiler."""
    return policy_of(
        [
            ExternalHook(
                app=p.app,
                object=".".join(p.path) or None,
                at=p.selector,
                run=None,
                on_error=None,
                declared_by=p.declared_by,
            )
            for p in points
        ]
    )


def _rows(block, declared_by="trait-agent"):
    return list(parse_app_bindings(block, declared_by=declared_by))


def _consent_row(
    selector: str,
    *,
    operation: str = "rack.transition",
    value: bool = True,
    declared_by: str = "trait-agent",
):
    return _rows(
        {"consent_gate": {operation: [{"at": [selector], "consent": value}]}},
        declared_by=declared_by,
    )


def test_consent_gate_rows_become_wrapper_policy_not_executable_checks():
    rows = [
        *_consent_row("plan->execute"),
        *_consent_row("review->done"),
        *_consent_row("pre-merge", operation="wt.merge"),
    ]

    points = _resolved_consent(rows)

    assert resolve_checks(rows, []) == ()
    assert policy_from(points) == {
        "rack.transition": ("plan->execute", "review->done"),
        "wt.merge": ("pre-merge",),
    }


def test_a_later_trait_switching_wrapper_consent_off_warns(capsys):
    first = _consent_row("review->done", declared_by="trait-agent")
    second = _consent_row("review->done", value=False, declared_by="trait-late")

    assert _resolved_consent([*first, *second]) == ()

    said = capsys.readouterr().err
    assert said.startswith("WARN:")
    assert "'trait-agent'" in said and "'trait-late'" in said
    assert "review->done" in said and "apps.consent_gate.rack.transition" in said


def test_redeclaring_the_same_wrapper_consent_is_idempotent_and_silent(capsys):
    trait = _consent_row("review->done", declared_by="trait-agent")
    role = _consent_row("review->done", declared_by="maintainer")

    resolved = _resolved_consent([*trait, *role])

    assert [(point.selector, point.declared_by) for point in resolved] == [
        ("review->done", "trait-agent")
    ]
    assert capsys.readouterr().err == ""


def test_arming_a_wrapper_point_after_false_does_not_warn(capsys):
    off = _consent_row("review->done", value=False, declared_by="trait-a")
    on = _consent_row("review->done", declared_by="trait-b")

    assert [point.selector for point in _resolved_consent([*off, *on])] == ["review->done"]
    assert capsys.readouterr().err == ""


def _shipped_consent(role: str) -> set[tuple[str, tuple[str, ...], str]]:
    """Consent points the flat library actually folds into ``role``.

    ``Composer.compose`` still reads ``composition.apps``, which the shipped
    files no longer carry. The plan's external hooks are the declaration.
    """
    from ai_hats_core.diagnostics import Level
    from ai_hats_core.layout import ProjectLayout

    from ai_hats.processing import compose
    from ai_hats.processing.roots import candidate_roots

    diagnostics: list = []
    plan = compose(
        role,
        candidate_roots([_LIBRARY], builtin_root=_LIBRARY),
        layout=ProjectLayout(root=_REPO_ROOT, base=_REPO_ROOT / ".agent" / "ai-hats"),
        diagnostics=diagnostics,
    )
    fatal = [item.text for item in diagnostics if item.level is Level.FATAL]
    assert fatal == [], fatal
    return {
        (hook.app, (hook.object,), hook.at)
        for hook in plan.hooks.external
        if hook.app == "consent_gate" and hook.object is not None
    }


@pytest.mark.parametrize(
    "role",
    [
        "hypothesis-intake",
        "initial-wizard",
        "judge-auditor",
        "role-auditor",
        "role-judge",
        "session-reviewer",
    ],
)
def test_a_role_without_trait_agent_declares_only_the_removal_question(role):
    assert _shipped_consent(role) == {("consent_gate", ("fs.remove",), "critical-path")}


def _terms(path: Path) -> list[str]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [word for word in str(data.get("expr") or "").split() if word not in {"+", "-"}]


def _hook(path: Path) -> dict:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    assert isinstance(data, dict), path
    return data


def test_every_trait_carrying_the_gate_declares_the_removal_question():
    """ADR-0039 D4: where `safety_gate.py` stands, the rm timer goes only with the declaration."""
    removal = _hook(_LIBRARY / "core/hooks/consent/fs.remove/critical-path.yaml")
    assert removal["kind"] == "consent"
    assert removal["operation"] == "fs.remove"
    assert removal["at"] == "critical-path"

    carriers = []
    for config in sorted(_LIBRARY.rglob("*.yaml")):
        data = yaml.safe_load(config.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict) or data.get("type") != "composite":
            continue
        if "safety-guard" not in ComponentConfig.from_yaml(config).composition.skills:
            continue
        carriers.append(config.stem)
        assert "fs.remove::critical-path" in _terms(config), config

    assert {"trait-agent", "trait-base", "trait-analyst-base"} <= set(carriers)


def test_a_lifecycle_role_declares_only_external_wrapper_consent():
    assert _shipped_consent("maintainer") == {
        ("consent_gate", ("rack.transition",), "plan->execute"),
        # HATS-1752: every road into `done`, not the review edge alone.
        ("consent_gate", ("rack.transition",), "->done"),
        ("consent_gate", ("wt.merge",), "pre-merge"),
        # ADR-0031 D4: the teardown road, which no hook saw before.
        ("consent_gate", ("wt.discard",), "pre-discard"),
        # ADR-0039: the harness's own rm prompt times out, so the gate asks.
        ("consent_gate", ("fs.remove",), "critical-path"),
    }


def _workflow_gates(carrier: Path) -> list[dict]:
    """Workflow hooks the carrier's ``expr`` names. A file nobody names is unbound."""
    hook_dir = carrier.parent / "hooks" / "quality-gate"
    gates = []
    for term in _terms(carrier):
        path = hook_dir / f"{term}.yaml"
        if not path.is_file():
            continue
        data = _hook(path)
        if data.get("kind") == "workflow":
            gates.append(data)
    return gates


def test_the_carried_gate_does_not_own_consent():
    gates = _workflow_gates(_LIBRARY / "ai-hats-dev/ai-hats-gates.yaml")

    assert gates, "the carrier trait binds no gate at all"
    for gate in gates:
        assert gate["on_error"] == "refuse", gate
        assert "consent" not in gate, (
            f"{gate['run']} declares consent; consent is session middleware "
            "(ADR-0030 D1/D3), never a gate's own business"
        )


def test_the_shipped_question_rides_every_road_into_done():
    """HATS-1752, translated into the wrapper's declaration (HATS-1736 review).

    The card widened the question from `review->done` to `->done` because master
    must be asked about from ANY road, the forced close included. The declaration
    is the consent hook the trait names; without this the next narrowing would
    pass every gate — the wrapper matches on the target alone, so a narrow
    spelling breaks nothing today and everything the day a selector-aware
    matcher arrives.
    """
    trait = _LIBRARY / "core/trait-agent.yaml"
    terms = _terms(trait)
    assert "rack.transition::plan-execute" in terms
    assert "rack.transition::done" in terms

    consent = _LIBRARY / "core/hooks/consent/rack.transition"
    entering = _hook(consent / "plan-execute.yaml")
    closing = _hook(consent / "done.yaml")
    assert entering["kind"] == "consent" and entering["operation"] == "rack.transition"
    assert closing["kind"] == "consent" and closing["operation"] == "rack.transition"
    assert entering["at"] == "plan->execute", (
        "`plan->execute` stays EXACT because entering implementation is one edge, not a family"
    )
    assert closing["at"] == "->done", "the question must ride every road into `done`"

    # By NAME, never by being the only row: the carrier binds a gate per edge, and
    # the one this pairs with is the `->done` gate specifically.
    rows = _workflow_gates(_LIBRARY / "ai-hats-dev/ai-hats-gates.yaml")
    done_rows = [row for row in rows if str(row.get("run") or "").endswith("done-gate.sh")]
    assert len(done_rows) == 1, f"exactly one ->done gate, found: {[r.get('run') for r in rows]}"
    assert done_rows[0]["at"] == "->done", "the gate and the question must cover one set"


def test_the_shipped_declaration_compiles_to_a_policy_that_protects_done():
    """The other half: the YAML above must survive the wrapper's own compiler and
    come out protecting `done`, not merely mentioning it."""
    trait = _rows(
        {
            "consent_gate": {
                "rack.transition": [{"at": ["plan->execute", "->done"], "consent": True}],
                "wt.merge": [{"at": ["pre-merge"], "consent": True}],
            }
        }
    )
    sink: list = []

    policy = policy_from(_resolved_consent(trait, sink))

    assert "->done" in policy["rack.transition"]
    assert policy["wt.merge"] == ("pre-merge",)
