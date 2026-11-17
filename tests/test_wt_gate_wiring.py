"""HATS-857 — worktree-isolation's PreToolUse gates, composed by trait-agent,
and zero-egress.

Fail-under-revert wiring proof: drop a hook yaml or the ``trait-agent``
attachment and these go red. Materialization itself is covered by
``test_assembler_runtime_hooks.py``; the hook's runtime behaviour is covered
by ``tests/e2e/test_wt_gate_hook.py``.
"""

import importlib.util
import json
from pathlib import Path

import yaml

from ai_hats.constants import HOOK_PRE_TOOL_USE
from ai_hats.models import ComponentConfig

REPO_ROOT = Path(__file__).resolve().parent.parent
LIB = REPO_ROOT / "packages/ai-hats-library/src/ai_hats_library"
SKILL_DIR = LIB / "core/skills/worktree-isolation"
HOOK = SKILL_DIR / "hooks/wt_gate.py"
INTERP_HOOK = SKILL_DIR / "hooks/wt_interpreter_gate.py"
GATE_YAML = LIB / "core/hooks/worktree-isolation/wt_gate.yaml"
INTERP_YAML = LIB / "core/hooks/worktree-isolation/wt_interpreter_gate.yaml"
EXTS_JSON = SKILL_DIR / "hooks/code_extensions.json"
TRAIT_CFG = LIB / "core/trait-agent.yaml"


def _terms(path: Path) -> list[str]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [word for word in str(data.get("expr") or "").split() if word not in {"+", "-"}]


def _assert_runtime(hook_yaml: Path, *, matcher: str, script: Path) -> None:
    data = yaml.safe_load(hook_yaml.read_text(encoding="utf-8"))
    assert data["type"] == "hook"
    assert data["kind"] == "runtime"
    assert data["at"] == HOOK_PRE_TOOL_USE
    assert data["matcher"] == matcher
    assert (hook_yaml.parent / data["run"]).resolve() == script.resolve()


def _load_hook_module():
    spec = importlib.util.spec_from_file_location("wt_gate", HOOK)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_declares_pretooluse_hook():
    _assert_runtime(GATE_YAML, matcher="Edit|Write|MultiEdit", script=HOOK)


def test_declares_the_bash_interpreter_gate():
    """HATS-1856 — the same skill's just-in-time guard, on a different matcher."""
    _assert_runtime(INTERP_YAML, matcher="Bash", script=INTERP_HOOK)


def test_hook_script_present_and_executable():
    for hook in (HOOK, INTERP_HOOK):
        assert hook.is_file(), hook
        assert hook.stat().st_mode & 0o111, f"{hook.name} must be executable"


def test_trait_agent_composes_skill():
    cfg = ComponentConfig.from_yaml(TRAIT_CFG)
    assert "worktree-isolation" in cfg.composition.skills, (
        f"trait-agent must compose it; got {cfg.composition.skills!r}"
    )
    terms = _terms(TRAIT_CFG)
    assert "wt_gate" in terms
    assert "wt_interpreter_gate" in terms


def test_hook_is_zero_egress():
    src = HOOK.read_text() + INTERP_HOOK.read_text()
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
    assert not hits, f"zero-egress violated — network surface in a hook: {hits}"


def test_extensions_json_is_grouped_by_language():
    data = json.loads(EXTS_JSON.read_text())
    langs = {k: v for k, v in data.items() if not k.startswith("_")}
    assert langs, "code_extensions.json must list at least one language group"
    for lang, exts in langs.items():
        assert isinstance(exts, list) and exts, f"{lang} must be a non-empty list"
        assert all(isinstance(e, str) and e.startswith(".") for e in exts), (
            f"{lang} extensions must be dotted strings; got {exts!r}"
        )
    # Config files are in scope (HATS-857 review): concurrent main-checkout edits
    # of shared config corrupt each other.
    assert ".yaml" in langs.get("config", []), "config group must include .yaml"


def test_embedded_default_mirrors_json():
    """The embedded _DEFAULT_LANGS fallback must match the shipped JSON, so the
    flattened library/hooks/ copy (which loses the sibling file) behaves the same."""
    mod = _load_hook_module()
    embedded = frozenset(e for exts in mod._DEFAULT_LANGS.values() for e in exts)
    from_json = mod._read_exts_json(EXTS_JSON)
    assert from_json == embedded, (
        "code_extensions.json and wt_gate._DEFAULT_LANGS drifted; "
        f"json-only={from_json - embedded}, embedded-only={embedded - from_json}"
    )
