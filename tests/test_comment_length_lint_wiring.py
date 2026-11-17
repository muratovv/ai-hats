"""HATS-842 — comment-length-lint's hook file, composed by dev::python, zero-egress.

Fail-under-revert wiring proof: drop the hook yaml or the ``dev::python``
attachment and these go red. Materialization itself is covered by
``test_assembler_runtime_hooks.py``.
"""

from pathlib import Path

import yaml

from ai_hats.constants import HOOK_POST_TOOL_USE
from ai_hats.models import ComponentConfig

REPO_ROOT = Path(__file__).resolve().parent.parent
LIB = REPO_ROOT / "packages/ai-hats-library/src/ai_hats_library"
SKILL_DIR = LIB / "usage/skills/comment-length-lint"
HOOK = SKILL_DIR / "hooks/comment_length_lint.py"
HOOK_YAML = LIB / "usage/hooks/comment-length-lint/comment_length_lint.yaml"
TRAIT = LIB / "usage/dev/python.yaml"


def _terms(path: Path) -> list[str]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [word for word in str(data.get("expr") or "").split() if word not in {"+", "-"}]


def test_declares_posttooluse_hook():
    data = yaml.safe_load(HOOK_YAML.read_text(encoding="utf-8"))
    assert data["type"] == "hook"
    assert data["kind"] == "runtime"
    assert data["at"] == HOOK_POST_TOOL_USE
    assert data["matcher"] == "Edit|Write|MultiEdit"
    assert (HOOK_YAML.parent / data["run"]).resolve() == HOOK.resolve()


def test_hook_script_present_and_executable():
    assert HOOK.is_file()
    assert HOOK.stat().st_mode & 0o111, "hook must be executable"


def test_dev_python_trait_composes_skill():
    cfg = ComponentConfig.from_yaml(TRAIT)
    assert "comment-length-lint" in cfg.composition.skills, (
        f"dev::python must compose it; got {cfg.composition.skills!r}"
    )
    assert "comment_length_lint" in _terms(TRAIT)


def test_hook_is_zero_egress():
    src = HOOK.read_text()
    banned = (
        "import socket",
        "import urllib",
        "import http",
        "import ftplib",
        "import requests",
        "import httpx",
        "urllib.request",
    )
    hits = [b for b in banned if b in src]
    assert not hits, f"zero-egress violated — network surface in hook: {hits}"
