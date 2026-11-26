"""``ai-hats config show-prompt`` materializes role prompts on demand.

HATS-452 Phase 1. The CLI command is the user-facing surface for "what would
the agent actually see for role X". Verifies text and ``--stats`` modes; real
composition + real provider rendering, only ``bootstrap_or_die`` stubbed.

Moved out of ``tests/e2e/`` by HATS-1493 — in-process ``CliRunner``, no
binary, so the ``dev_rule_e2e_gate`` claim it carried was false (see the card).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from ai_hats.assembler import Assembler
from ai_hats.cli import main
from ai_hats.models import ProjectConfig
from ai_hats.paths import PROJECT_CONFIG


REPO_ROOT = Path(__file__).resolve().parent.parent.parent
LIB_CORE = REPO_ROOT / "packages" / "ai-hats-library" / "src" / "ai_hats_library" / "core"
LIB_USAGE = REPO_ROOT / "packages" / "ai-hats-library" / "src" / "ai_hats_library" / "usage"


@pytest.fixture
def project_with_dev_python(tmp_path: Path, monkeypatch) -> Path:
    """Tmp project pointing at this repo's library layers (core + usage)
    so the real composition is exercised.
    """
    project = tmp_path / "proj"
    project.mkdir()
    ProjectConfig(
        provider="claude",
        library_paths=[str(LIB_CORE), str(LIB_USAGE)],
        ai_hats_dir=".agent/ai-hats",
        active_role="dev-python",
        default_role="dev-python",
    ).save(project / PROJECT_CONFIG)
    asm = Assembler(project, library_paths=[LIB_CORE, LIB_USAGE])
    asm.init()
    asm.set_role("dev-python", provider_name="claude")
    monkeypatch.chdir(project)
    # bootstrap_or_die does a self-update probe — stub for offline / CI.
    import ai_hats._bootstrap as boot

    monkeypatch.setattr(boot, "bootstrap_or_die", lambda: None)
    return project


def test_show_prompt_text_mode_active_role(project_with_dev_python):
    """``ai-hats config show-prompt`` with no flags prints the active
    role's full system prompt, containing trait + role injection bodies
    (HATS-452 regression marker)."""
    res = CliRunner().invoke(main, ["config", "show-prompt"])
    assert res.exit_code == 0, f"exit={res.exit_code}, output:\n{res.output}"
    out = res.output
    # Section header invariants.
    assert "## PRIORITIES" in out
    assert "## RULES" in out
    # HATS-701: claude provider suppresses the AVAILABLE SKILLS index —
    # show-prompt mirrors the real prompt (skills reach the agent via the
    # native --plugin-dir registry, not the system prompt).
    assert "## AVAILABLE SKILLS" not in out
    # Injection bodies between PRIORITIES and RULES (the HATS-452 fix).
    assert "## PYTHON DEVELOPMENT" in out, "dev::python trait injection missing"
    assert "Agent Protocol" in out, "trait-agent injection missing"
    assert "PYTHON DEVELOPMENT ASSISTANT" in out, "role dev-python's own injection missing"
    # Body opens where its first member appears, ahead of PRIORITIES (ADR-0035 D5).
    pri = out.find("## PRIORITIES")
    rules = out.find("## RULES")
    body_start = out.find("PYTHON DEVELOPMENT ASSISTANT")
    assert 0 <= body_start < pri < rules


def test_show_prompt_explicit_role(project_with_dev_python):
    """``--role`` switches composition without touching active_role."""
    res = CliRunner().invoke(main, ["config", "show-prompt", "--role", "assistant"])
    assert res.exit_code == 0, f"exit={res.exit_code}, output:\n{res.output}"
    out = res.output
    # Assistant does not compose dev::python, but DOES carry trait-agent.
    assert "Agent Protocol" in out
    assert "## PYTHON DEVELOPMENT" not in out, "assistant should not carry dev::python markers"


def test_show_prompt_stats_mode_emits_json(project_with_dev_python):
    """``--stats`` emits JSON with composition counts; first key in the
    object is ``role`` (alphabetic insertion-order from MaterializeSystemPrompt)."""
    res = CliRunner().invoke(main, ["config", "show-prompt", "--stats"])
    assert res.exit_code == 0, f"exit={res.exit_code}, output:\n{res.output}"
    payload = json.loads(res.output)
    assert payload["role"] == "dev-python"
    assert payload["provider"] == "claude"
    assert payload["prompt_chars"] > 1000
    assert payload["skill_count"] >= 1
    assert len(payload["prompt_members"]) >= 1
