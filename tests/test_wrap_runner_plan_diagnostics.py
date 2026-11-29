"""Seam tests for ``WrapRunner._lint_materialization_plan``."""

from __future__ import annotations

from types import SimpleNamespace

from ai_hats_core.diagnostics import Diagnostic, Level
from ai_hats_core.layout import ProjectLayout

from ai_hats.wrap_runner import WrapRunner


def _runner(project, provider):
    from ai_hats.composition_payload import CompositionPayload
    from ai_hats.hooks_manager import HooksManager
    from ai_hats.models import ProjectConfig
    from ai_hats_core import CompositionResult
    from ai_hats_observe import SessionManager, SidecarTracer

    hooks = HooksManager(
        ProjectLayout.at(project),
        ProjectConfig(),
        resolve_provider=lambda name: None,
    )
    payload = CompositionPayload(
        result=CompositionResult(name="t", priorities=[], rules=[], skills=[], injections=[]),
        provider=provider,
        effective_role="t",
        hooks=hooks,
    )
    return WrapRunner(
        ProjectLayout.at(project),
        payload,
        session_mgr=SessionManager(project, runs_dir=ProjectLayout.at(project).sessions.runs),
        tracer_factory=SidecarTracer,
    )


def _session(traces):
    return SimpleNamespace(session_id="sess-1", log_sys=lambda msg: traces.append(msg))


def test_provider_plan_diagnostics_become_startup_notices(tmp_path):
    diags = [
        Diagnostic(Level.WARN, "file too large", remedy="run: ai-hats list tokens dots-hat"),
        Diagnostic(Level.NOTE, "ok"),
    ]
    seen: list[object] = []
    provider = SimpleNamespace(
        plan_diagnostics=lambda plan: (seen.append(plan), diags)[1],
    )
    fake_plan = object()
    traces: list[str] = []

    notices = _runner(tmp_path, provider)._lint_materialization_plan(_session(traces), fake_plan)

    assert seen == [fake_plan]
    assert [(n.level, n.text) for n in notices] == [
        ("warn", "file too large\n    run: ai-hats list tokens dots-hat"),
        ("note", "ok"),
    ]
    assert traces


def test_clean_plan_yields_no_notices(tmp_path):
    provider = SimpleNamespace(plan_diagnostics=lambda plan: [])

    assert _runner(tmp_path, provider)._lint_materialization_plan(_session([]), object()) == []


def test_missing_provider_or_plan_is_skipped(tmp_path):
    provider = SimpleNamespace(plan_diagnostics=lambda plan: [Diagnostic(Level.WARN, "x")])

    assert _runner(tmp_path, None)._lint_materialization_plan(_session([]), object()) == []
    assert _runner(tmp_path, provider)._lint_materialization_plan(_session([]), None) == []


def test_plan_diagnostics_failure_is_fail_open(tmp_path):
    def _boom(plan):
        raise RuntimeError("boom")

    provider = SimpleNamespace(plan_diagnostics=_boom)
    traces: list[str] = []

    assert _runner(tmp_path, provider)._lint_materialization_plan(_session(traces), object()) == []
    assert any("plan diagnostics FAILED" in t for t in traces)
