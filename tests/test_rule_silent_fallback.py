"""The silent-fallback rule left the prompt. The hook refuses the edit."""

from __future__ import annotations

from pathlib import Path

import yaml
from ai_hats_core.layout import ProjectLayout

from ai_hats.paths.constants import LIBRARY_LAYERS
from ai_hats.processing import Root, compose
from ai_hats.provenance import ComponentLayer

REPO_ROOT = Path(__file__).resolve().parent.parent
LIBRARY = REPO_ROOT / "packages" / "ai-hats-library" / "src" / "ai_hats_library"
ROOTS = [Root(LIBRARY / layer, ComponentLayer.BUILT_IN) for layer in LIBRARY_LAYERS]


def test_the_rule_file_is_gone() -> None:
    assert not (LIBRARY / "usage/rules/dev_rule_silent_fallback").exists()
    assert not (LIBRARY / "usage/rules/dev_rule_silent_fallback.md").exists()


def test_the_python_trait_carries_the_hook_not_the_rule() -> None:
    path = LIBRARY / "usage/dev/python.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    terms = [word for word in str(data.get("expr") or "").split() if word not in {"+", "-"}]
    assert "dev_rule_silent_fallback" not in terms
    assert "silent-fallback-gate" not in terms
    assert "silent_fallback_gate" in terms
    prompt_text = (LIBRARY / "usage/dev/python/prompt.md").read_text(encoding="utf-8")
    assert "dev_rule_silent_fallback" not in prompt_text


def test_a_go_role_is_not_handed_the_python_gate() -> None:
    plan = compose("go-dev", ROOTS, layout=ProjectLayout.at(REPO_ROOT), diagnostics=[])
    assert "dev_rule_silent_fallback" not in plan.prompt.text
    assert "skills::silent-fallback-gate" not in {s.name for s in plan.skills}


def test_python_composition_keeps_backlog_discipline_and_drops_the_rule() -> None:
    plan = compose(
        "trait-agent + dev::python", ROOTS, layout=ProjectLayout.at(REPO_ROOT), diagnostics=[]
    )
    assert "### dev_rule_silent_fallback" not in plan.prompt.text
    assert "### rule_backlog_discipline" in plan.prompt.text
    assert "skills::silent-fallback-gate" not in {s.name for s in plan.skills}
    assert any(hook.run.path.name == "silent_fallback_gate.py" for hook in plan.hooks.runtime)
