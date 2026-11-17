"""HATS-632 — the tool-call-hygiene PreToolUse Bash guard is a hook file.

Fail-under-revert wiring proof: drop the hook yaml and this goes red.
Materialization itself is covered by ``test_assembler_runtime_hooks.py``;
here we pin the shipped declaration.
"""

from pathlib import Path

import yaml

from ai_hats.constants import HOOK_PRE_TOOL_USE

REPO_ROOT = Path(__file__).resolve().parent.parent
LIB = REPO_ROOT / "packages/ai-hats-library/src/ai_hats_library"
SKILL_DIR = LIB / "core/skills/tool-call-hygiene"
HOOK_YAML = LIB / "core/hooks/tool-call-hygiene/tool_call_hygiene_guard.yaml"


def test_declares_pretooluse_bash_guard():
    data = yaml.safe_load(HOOK_YAML.read_text(encoding="utf-8"))
    assert data["type"] == "hook"
    assert data["kind"] == "runtime"
    assert data["at"] == HOOK_PRE_TOOL_USE
    assert data["matcher"] == "Bash"
    run = (HOOK_YAML.parent / data["run"]).resolve()
    assert run == (SKILL_DIR / "hooks/tool_call_hygiene_guard.sh").resolve(), data["run"]


def test_guard_script_present_and_executable():
    script = SKILL_DIR / "hooks/tool_call_hygiene_guard.sh"
    assert script.is_file()
    assert script.stat().st_mode & 0o111, "guard script must be executable"
