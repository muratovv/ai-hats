"""AgySurface.plan_diagnostics — pre-launch rule size and token budget checks."""

from __future__ import annotations

from pathlib import Path
import dataclasses

from ai_hats_core.diagnostics import Level
from ai_hats_core.layout import ProjectLayout

from ai_hats.materialization import describe_write_text
from ai_hats.session_artifacts import RunMode, SessionPolicy
from ai_hats.surfaces.agy.provider import AgySurface
from ai_hats.surfaces.plan import (
    CompositionPlan,
    Hooks,
    Host,
    MaterializationPlan,
    Prompt,
    PromptBlock,
    PromptMember,
)


def _plan_for(
    tmp_path: Path,
    text: str,
    *,
    role: str = "dots-hat",
    run_mode: RunMode = RunMode.HITL,
    policy: SessionPolicy | None = None,
) -> MaterializationPlan:
    composition = CompositionPlan(
        identity=role,
        prompt=Prompt(
            blocks=(
                PromptBlock(
                    name=None,
                    members=(PromptMember(name=f"{role}::prompt", text=text, heading=None),),
                ),
            )
        ),
        skills=(),
        hooks=Hooks(runtime=(), external=()),
        trace=(),
    )
    return AgySurface().plan(
        composition,
        run_mode=run_mode,
        policy=policy or SessionPolicy(context=True, hooks=False),
        root=tmp_path / "sess",
        layout=ProjectLayout.at(tmp_path / "proj"),
        host=Host(python=Path("/usr/bin/python3"), path="/usr/bin", commands={}),
    )


def test_file_over_hard_byte_limit_warns_with_truncation_count(tmp_path: Path):
    plan = _plan_for(tmp_path, "x" * 24_001, role="dots-hat")

    diags = AgySurface().plan_diagnostics(plan)

    assert len(diags) == 1
    diag = diags[0]
    assert diag.level is Level.WARN
    assert "GEMINI.md" in diag.text
    assert "dots-hat" in diag.text
    assert "24,001 B" in diag.text
    assert "1 B" in diag.text
    assert "truncat" in diag.text.lower()
    assert diag.remedy == "run: ai-hats list tokens dots-hat"


def test_file_approaching_byte_limit_warns_with_headroom(tmp_path: Path):
    assert AgySurface().plan_diagnostics(_plan_for(tmp_path, "x" * 19_999)) == []

    for size, expected_headroom in ((20_000, "4,000 B"), (24_000, "0 B")):
        diags = AgySurface().plan_diagnostics(_plan_for(tmp_path, "x" * size, role="maintainer"))
        assert len(diags) == 1
        assert diags[0].level is Level.WARN
        assert "approaching" in diags[0].text
        assert expected_headroom in diags[0].text
        assert "truncat" not in diags[0].text.lower()
        assert diags[0].remedy == "run: ai-hats list tokens maintainer"


def _plan_with_sharded_rules(
    tmp_path: Path, chunks: list[str], *, role: str = "big"
) -> MaterializationPlan:
    base = _plan_for(tmp_path, "small", role=role)
    rules_dir = base.root / "rules" / ".agents" / "rules"
    extra = tuple(
        describe_write_text(rules_dir / f"r{i}.md", body) for i, body in enumerate(chunks)
    )
    kept = tuple(e for e in base.entries if e.target != base.root / "rules" / "GEMINI.md")
    return dataclasses.replace(base, entries=kept + extra, context=None)


def test_aggregate_rules_token_budget_thresholds(tmp_path: Path):
    # Each shard stays <20,000 B so only the aggregate token budget triggers.
    below = _plan_with_sharded_rules(
        tmp_path, ["x" * 15_996, "x" * 16_000, "x" * 16_000, "x" * 16_000]
    )
    assert AgySurface().plan_diagnostics(below) == []

    approaching = _plan_with_sharded_rules(tmp_path, ["x" * 16_000] * 4, role="maintainer")
    diags = AgySurface().plan_diagnostics(approaching)
    assert len(diags) == 1
    assert diags[0].level is Level.WARN
    assert "approaching" in diags[0].text
    assert "16,000" in diags[0].text
    assert "20,000" in diags[0].text
    assert diags[0].remedy == "run: ai-hats list tokens maintainer"

    exceeded = _plan_with_sharded_rules(tmp_path, ["x" * 16_000] * 5 + ["xxxx"], role="dots-hat")
    diags = AgySurface().plan_diagnostics(exceeded)
    assert len(diags) == 1
    assert diags[0].level is Level.WARN
    assert "exceeds" in diags[0].text
    assert "20,001" in diags[0].text
    assert "demoted" in diags[0].text
    assert diags[0].remedy == "run: ai-hats list tokens dots-hat"


def test_multibyte_utf8_measured_in_bytes_not_chars(tmp_path: Path):
    # 12,500 Cyrillic chars = 25,000 UTF-8 bytes (>24,000 B) despite len(str) < 20,000.
    plan = _plan_for(tmp_path, "я" * 12_500, role="ru-role")

    diags = AgySurface().plan_diagnostics(plan)

    assert len(diags) == 1
    assert "25,000 B" in diags[0].text
    assert "1,000 B" in diags[0].text
    assert "truncat" in diags[0].text.lower()


def test_non_rule_entries_under_rules_dir_are_ignored(tmp_path: Path):
    base = _plan_for(tmp_path, "small", policy=SessionPolicy(context=True, hooks=True))
    huge_hooks = describe_write_text(
        base.root / "rules" / ".agents" / "hooks.json", "{" + " " * 30_000 + "}"
    )
    entries = tuple(huge_hooks if e.target == huge_hooks.target else e for e in base.entries)
    plan = dataclasses.replace(base, entries=entries)

    assert AgySurface().plan_diagnostics(plan) == []


def test_automate_and_no_context_stay_silent(tmp_path: Path):
    huge = "x" * 35_000
    assert AgySurface().plan_diagnostics(_plan_for(tmp_path, huge, run_mode=RunMode.AUTOMATE)) == []
    assert (
        AgySurface().plan_diagnostics(
            _plan_for(tmp_path, huge, policy=SessionPolicy(context=False, hooks=False))
        )
        == []
    )


def test_role_expression_with_spaces_is_shell_quoted_in_remedy(tmp_path: Path):
    plan = _plan_for(tmp_path, "x" * 25_000, role="maintainer + skill-engineer")

    (diag,) = AgySurface().plan_diagnostics(plan)

    assert diag.remedy == "run: ai-hats list tokens 'maintainer + skill-engineer'"


def test_base_surface_default_returns_empty(tmp_path: Path):
    from ai_hats.surfaces.claude.provider import ClaudeSurface

    plan = _plan_for(tmp_path, "x" * 35_000)
    assert ClaudeSurface().plan_diagnostics(plan) == []
