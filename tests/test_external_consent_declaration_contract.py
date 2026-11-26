"""Composition declares external command consent; tools do not consume it."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ai_hats.consent_wrapper import policy_of
from ai_hats.surfaces.plan import ExternalHook

_REPO_ROOT = Path(__file__).resolve().parent.parent
_LIBRARY = _REPO_ROOT / "packages" / "ai-hats-library" / "src" / "ai_hats_library"


def _shipped_consent(role: str) -> set[tuple[str, tuple[str, ...], str]]:
    """Consent points the flat library folds into ``role``."""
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
        "initial-wizard",
        "judge",
        "judge-auditor",
        "role-judge",
        "session-reviewer",
    ],
)
def test_a_role_without_trait_agent_declares_only_the_removal_question(role):
    assert _shipped_consent(role) == {("consent_gate", ("fs.remove",), "critical-path")}


def test_tool_less_classifier_declares_no_consent_points():
    assert _shipped_consent("hypothesis-intake") == set()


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
        terms = _terms(config)
        if not any(t == "safety-guard" or t.endswith("::safety-guard") for t in terms):
            continue
        carriers.append(config.stem)
        assert "fs.remove::critical-path" in terms, config

    assert {"safety-block"} <= set(carriers)
    assert "safety-block" in _terms(_LIBRARY / "core/trait-base.yaml")


def test_a_lifecycle_term_declares_only_external_wrapper_consent():
    assert _shipped_consent("trait-agent") == {
        ("consent_gate", ("rack.transition",), "plan->execute"),
        ("consent_gate", ("rack.transition",), "->done"),
        ("consent_gate", ("wt.merge",), "pre-merge"),
        ("consent_gate", ("wt.discard",), "pre-discard"),
    }
    assert _shipped_consent("trait-base + trait-agent") == {
        ("consent_gate", ("rack.transition",), "plan->execute"),
        ("consent_gate", ("rack.transition",), "->done"),
        ("consent_gate", ("wt.merge",), "pre-merge"),
        ("consent_gate", ("wt.discard",), "pre-discard"),
        ("consent_gate", ("fs.remove",), "critical-path"),
    }


def _workflow_gates(carrier: Path) -> list[dict]:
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
    gates = _workflow_gates(_REPO_ROOT / "libraries/ai-hats-quality-gate.yaml")

    assert gates, "the carrier trait binds no gate at all"
    for gate in gates:
        assert gate["on_error"] == "refuse", gate
        assert "consent" not in gate, (
            f"{gate['run']} declares consent; consent is session middleware "
            "(ADR-0030 D1/D3), never a gate's own business"
        )


def test_the_shipped_question_rides_every_road_into_done():
    trait = _LIBRARY / "core/trait-agent.yaml"
    terms = _terms(trait)
    assert "rack.transition::plan-execute" in terms
    assert "rack.transition::done" in terms

    consent = _LIBRARY / "core/hooks/consent/rack.transition"
    entering = _hook(consent / "plan-execute.yaml")
    closing = _hook(consent / "done.yaml")
    assert entering["kind"] == "consent" and entering["operation"] == "rack.transition"
    assert closing["kind"] == "consent" and closing["operation"] == "rack.transition"
    assert entering["at"] == "plan->execute"
    assert closing["at"] == "->done"

    rows = _workflow_gates(_REPO_ROOT / "libraries/ai-hats-quality-gate.yaml")
    done_rows = [row for row in rows if str(row.get("run") or "").endswith("done-gate.sh")]
    assert len(done_rows) == 1, f"exactly one ->done gate, found: {[r.get('run') for r in rows]}"
    assert done_rows[0]["at"] == "->done"


def test_the_shipped_declaration_compiles_to_a_policy_that_protects_done():
    hooks = [
        ExternalHook("consent_gate", "rack.transition", "plan->execute", None, None, "trait-agent"),
        ExternalHook("consent_gate", "rack.transition", "->done", None, None, "trait-agent"),
        ExternalHook("consent_gate", "wt.merge", "pre-merge", None, None, "trait-agent"),
    ]
    policy = policy_of(hooks)
    assert "->done" in policy["rack.transition"]
    assert policy["wt.merge"] == ("pre-merge",)
