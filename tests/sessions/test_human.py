"""E2E baseline for `ai-hats` (bare) — regression catcher for HATS-269.

Bare already migrated in HATS-267 (goes through human.yaml). These tests
lock the public behaviour so the post-migration code in HATS-269 (which
refactors _launch_session to use PipelineHarness) doesn't drift.
"""

from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from ai_hats.cli import main
from ai_hats_observe.artifacts import METRICS_JSON, TRACE_LOG
from ai_hats_core.layout import ProjectLayout


def test_human_with_reference_role(project_dir: Path, mock_runners):
    res = CliRunner().invoke(main, ["-r", "test-agent"])

    assert res.exit_code == 0, res.output
    # Routed to WrapRunner
    assert len(mock_runners["wrap_calls"]) == 1
    call = mock_runners["wrap_calls"][0]
    assert call["role"] == "test-agent"
    assert call["provider"] == "claude"
    assert call["extra_args"] == []
    # NB: session-review spawn is NOT done by the pipeline anymore — the
    # session_end auto-retro hook + auto_retro.py policy decide whether
    # to spawn (single source of truth, threshold-aware).


def test_human_with_role(project_dir: Path, mock_runners):
    res = CliRunner().invoke(main, ["--role", "assistant"])

    assert res.exit_code == 0, res.output
    call = mock_runners["wrap_calls"][0]
    assert call["role"] == "assistant"
    # HATS-452 (D2 in ADR-0005): WrapRunner has NO system_prompt_override
    # channel — the role's composition reaches the agent via
    # ``plan_session`` inside ``run_session``, not via a
    # pipeline-side string handoff. The launch step deliberately stops
    # forwarding ``system_prompt`` to WrapRunner.
    assert "system_prompt_override" not in call


def test_human_creates_session_artifacts(project_dir: Path, mock_runners):
    """Side-effect: session_dir + trace + metrics created."""
    res = CliRunner().invoke(main, ["-r", "test-agent"])
    assert res.exit_code == 0

    session_dirs = list(ProjectLayout.at(project_dir).sessions.runs.glob("session_*"))
    assert len(session_dirs) == 1
    sd = session_dirs[0]
    assert (sd / TRACE_LOG).exists()
    assert (sd / METRICS_JSON).exists()
