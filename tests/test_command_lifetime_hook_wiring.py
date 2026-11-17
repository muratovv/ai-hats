"""HATS-1873 — the command-lifetime PreToolUse Bash guard is a hook file.

Fail-under-revert wiring proof: drop the hook yaml, or the ``pre_bash_lifetime_guard``
term from trait-agent, and this goes red. Materialization itself is covered by
``test_assembler_runtime_hooks.py``; here we pin the shipped declaration.
"""

from pathlib import Path

import yaml

from ai_hats.constants import HOOK_PRE_TOOL_USE
from ai_hats.models import ComponentConfig

REPO_ROOT = Path(__file__).resolve().parent.parent
LIB = REPO_ROOT / "packages/ai-hats-library/src/ai_hats_library"
SKILL_DIR = LIB / "core/skills/command-lifetime"
HOOK_YAML = LIB / "core/hooks/command-lifetime/pre_bash_lifetime_guard.yaml"
TRAIT = LIB / "core/trait-agent.yaml"


def _terms(path: Path) -> list[str]:
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return [word for word in str(data.get("expr") or "").split() if word not in {"+", "-"}]


def test_declares_pretooluse_bash_guard():
    data = yaml.safe_load(HOOK_YAML.read_text(encoding="utf-8"))
    assert data["type"] == "hook"
    assert data["kind"] == "runtime"
    assert data["at"] == HOOK_PRE_TOOL_USE
    assert data["matcher"] == "Bash"
    run = (HOOK_YAML.parent / data["run"]).resolve()
    assert run == (SKILL_DIR / "hooks/pre_bash_lifetime_guard.sh").resolve(), data["run"]


def test_guard_script_present_and_executable():
    script = SKILL_DIR / "hooks/pre_bash_lifetime_guard.sh"
    assert script.is_file()
    assert script.stat().st_mode & 0o111, "guard script must be executable"


def test_attached_to_a_universal_trait():
    """A hook no expression names is a hook nothing materializes."""
    cfg = ComponentConfig.from_yaml(TRAIT)
    assert "command-lifetime" in cfg.composition.skills, (
        f"trait-agent must compose command-lifetime; got {cfg.composition.skills!r}"
    )
    assert "pre_bash_lifetime_guard" in _terms(TRAIT)
