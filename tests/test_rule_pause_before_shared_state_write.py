"""The pause rule left the prompt. The hook asks instead.

A composed prompt that still carries the heading means the always-on copy
came back. The sample assertion is the same render: a resolver that returned
an empty prompt would pass the absence check alone.
"""

from __future__ import annotations

from pathlib import Path

from ai_hats_core.layout import ProjectLayout

from ai_hats.paths.constants import LIBRARY_LAYERS
from ai_hats.processing import Root, compose
from ai_hats.provenance import ComponentLayer

REPO_ROOT = Path(__file__).resolve().parent.parent
LIBRARY = REPO_ROOT / "packages" / "ai-hats-library" / "src" / "ai_hats_library"
ROOTS = [Root(LIBRARY / layer, ComponentLayer.BUILT_IN) for layer in LIBRARY_LAYERS]


def _prompt(role: str) -> str:
    return compose(role, ROOTS, layout=ProjectLayout.at(REPO_ROOT), diagnostics=[]).prompt.text


def test_pause_rule_is_not_in_the_library() -> None:
    assert not (LIBRARY / "core/rules/rule_pause_before_shared_state_write").exists()
    assert not (LIBRARY / "core/rules/rule_pause_before_shared_state_write.md").exists()


def test_pause_rule_is_absent_and_backlog_discipline_remains() -> None:
    for term in ("trait-base + trait-agent", "dev-python"):
        composed = _prompt(term)
        assert "### rule_pause_before_shared_state_write" not in composed
        assert "### rule_backlog_discipline" in composed
