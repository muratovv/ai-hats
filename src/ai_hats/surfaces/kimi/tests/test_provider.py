"""Contract tests for ``KimiSurface``.

Pure-method assertions (no real kimi, no auth): the CLI shape (`-p` last with
its value), home detection and readiness, transcript resolution against the
``$KIMI_CODE_HOME/sessions`` layout, and the planned (ADR-0036) skill mirror
delivered via ``--skills-dir``.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from ai_hats.assembler import Assembler
from ai_hats.models import ProjectConfig
from ai_hats.paths import PROJECT_CONFIG
from ai_hats.processing import Root, compose
from ai_hats.provenance import ComponentLayer
from ai_hats.session_artifacts import RunMode, SessionPolicy
from ai_hats.session_plan import probe_host
from ai_hats.surfaces.kimi import KimiSurface
from ai_hats.surfaces.kimi.provider import _readiness_findings


def _fake_result() -> SimpleNamespace:
    return SimpleNamespace(
        priorities=["Reliability"],
        merged_injection="## ROLE\nbody",
        rules=[],
        skills=[],
        checks=(),
    )


def test_name_and_detection():
    surface = KimiSurface()
    assert surface.name == "kimi"
    assert surface.detected_home_dirs() == [".kimi-code"]


def test_system_prompt_path_is_unmanaged():
    """The role rides the session home's AGENTS.md only — a project-level
    managed block would double-deliver it (kimi injects both files)."""
    layout = SimpleNamespace(root=Path("/proj"))
    assert KimiSurface().system_prompt_path(layout) is None


def test_build_system_prompt_composes_sections():
    text = KimiSurface().build_system_prompt(_fake_result())
    assert "## ROLE" in text


def test_cli_command():
    assert KimiSurface().get_cli_command() == ["kimi"]
    assert KimiSurface().get_cli_command(["--plan"]) == ["kimi", "--plan"]


def test_run_command_puts_prompt_last_after_flags():
    cmd = KimiSurface().get_run_command(["kimi", "--skills-dir", "/s"], "PROMPT")
    # kimi misparses `-p --flag`: flags come first, `-p` takes the final value.
    # No --auto: print mode already runs with auto permissions and rejects it.
    assert cmd == [
        "kimi",
        "--skills-dir",
        "/s",
        "--output-format=stream-json",
        "-p",
        "PROMPT",
    ]


def test_run_command_strips_interactive_permission_flags():
    cmd = KimiSurface().get_run_command(["kimi", "--yolo"], "PROMPT")
    assert "--yolo" not in cmd
    assert cmd[-2:] == ["-p", "PROMPT"]


def test_readiness_install_when_binary_missing():
    findings = _readiness_findings({"PATH": ""}, which=lambda *a, **k: None)
    assert len(findings) == 1
    assert findings[0].reason == "install"


def test_readiness_reauthenticate_when_no_credentials(tmp_path: Path):
    home = tmp_path / "kimi-home"
    home.mkdir()
    findings = _readiness_findings(
        {"PATH": "/usr/bin"}, which=lambda *a, **k: "/usr/bin/kimi", home=home
    )
    assert len(findings) == 1
    assert findings[0].reason == "reauthenticate"


def test_readiness_clean_when_credentials_and_config_present(tmp_path: Path):
    home = tmp_path / "kimi-home"
    (home / "credentials").mkdir(parents=True)
    (home / "credentials" / "kimi-code-env-x.json").write_text("{}")
    (home / "config.toml").write_text('default_model = "kimi-code/k3"\n')
    findings = _readiness_findings(
        {"PATH": "/usr/bin"}, which=lambda *a, **k: "/usr/bin/kimi", home=home
    )
    assert findings == []


def _wire_session(home: Path, session_id: str) -> Path:
    wire = (
        home / "sessions" / "wd_proj_0123456789ab" / session_id / "agents" / "main" / "wire.jsonl"
    )
    wire.parent.mkdir(parents=True)
    wire.write_text('{"type":"metadata","protocol_version":1}\n')
    return wire


def test_resolve_transcript_exact_by_provider_session_id(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KIMI_CODE_HOME", str(tmp_path))
    wire = _wire_session(tmp_path, "session_abc")
    found = KimiSurface().resolve_transcript(
        Path("/anywhere"), "sid", provider_session_id="session_abc"
    )
    assert found == [wire]


def test_resolve_transcript_unknown_id_falls_back_to_mtime(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("KIMI_CODE_HOME", str(tmp_path))
    found = KimiSurface().resolve_transcript(
        Path("/anywhere"), "sid", provider_session_id="session_missing"
    )
    assert found == []


def _library(root: Path) -> Path:
    lib = root / "lib"
    skill_dir = lib / "skills" / "demo"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: demo\ndescription: test\nai_hats:\n  schema_version: 1\n  type: skill\n---\nbody\n"
    )
    role_dir = lib / "test-role"
    role_dir.mkdir(parents=True)
    (role_dir / "priorities.md").write_text(
        "---\nschema_version: 1\ntype: prompt\nblock: priorities\n---\n1. Reliability\n"
    )
    (role_dir / "prompt.md").write_text(
        "---\nschema_version: 1\ntype: prompt\nblock: body\n---\n## ROLE\nbody\n"
    )
    (lib / "test-role.yaml").write_text(
        "schema_version: 1\n"
        "type: composite\n"
        "expr: test-role::priorities + test-role::prompt + skills::demo\n"
        "tags: [role]\n"
    )
    return lib


@pytest.fixture
def kimi_project(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    monkeypatch.setenv("KIMI_CODE_HOME", str(tmp_path / "home" / ".kimi-code"))
    project = tmp_path / "proj"
    project.mkdir()
    lib = _library(tmp_path)
    ProjectConfig(provider="kimi", library_paths=[str(lib)]).save(project / PROJECT_CONFIG)
    asm = Assembler(project, library_paths=[lib])
    asm.init()
    composition = compose(
        "test-role",
        [Root(lib, ComponentLayer.BUILT_IN)],
        layout=asm.layout,
        diagnostics=[],
    )
    return asm, composition


def test_plan_mirrors_skills_and_passes_skills_dir(kimi_project):
    asm, composition = kimi_project
    surface = KimiSurface()
    plan = surface.plan(
        composition,
        run_mode=RunMode.HITL,
        policy=SessionPolicy(hooks=False, context=True),
        root=asm.layout.cache.session("sid"),
        layout=asm.layout,
        host=probe_host(),
    )
    skills_dir = str(asm.layout.cache.session("sid") / "skills")
    assert ["--skills-dir", skills_dir] == list(plan.launch.args)
    assert plan.surface == "kimi"


def _planned(kimi_project, run_mode):
    asm, composition = kimi_project
    return KimiSurface().plan(
        composition,
        run_mode=run_mode,
        policy=SessionPolicy(hooks=False, context=True),
        root=asm.layout.cache.session("sid"),
        layout=asm.layout,
        host=probe_host(),
    ), asm


def test_hitl_plan_writes_role_into_session_home_agents_md(kimi_project):
    plan, asm = _planned(kimi_project, RunMode.HITL)
    root = asm.layout.cache.session("sid")
    agents_md = root / "kimi-home" / "AGENTS.md"
    entry = next(e for e in plan.entries if e.target == agents_md)
    assert "## ROLE" in entry.content
    assert plan.context == agents_md
    # The session home always exists — kimi reads config and AGENTS.md from it.
    assert plan.env["KIMI_CODE_HOME"] == str(root / "kimi-home")
    assert plan.env["AI_HATS_RUN_MODE"] == "hitl"


def test_automate_plan_carries_role_inline_not_on_disk(kimi_project):
    plan, asm = _planned(kimi_project, RunMode.AUTOMATE)
    root = asm.layout.cache.session("sid")
    assert plan.context is None
    assert not any(e.target == root / "kimi-home" / "AGENTS.md" for e in plan.entries)
    # …but the home still exists: hooks and kimi's own session data need it.
    assert plan.env["KIMI_CODE_HOME"] == str(root / "kimi-home")


def test_split_initial_prompt_peels_the_first_bare_token():
    """kimi's CLI has no positional prompt — it must not reach argv."""
    surface = KimiSurface()
    prompt, rest = surface.split_initial_prompt(["fix the flaky test", "--model", "k3"])
    assert prompt == "fix the flaky test"
    assert rest == ["--model", "k3"]


def test_split_initial_prompt_keeps_flag_values_out_of_the_prompt():
    surface = KimiSurface()
    prompt, rest = surface.split_initial_prompt(["-m", "k3", "-S", "abc123", "do the thing"])
    assert prompt == "do the thing"
    assert rest == ["-m", "k3", "-S", "abc123"]


def test_split_initial_prompt_is_none_without_a_bare_token():
    surface = KimiSurface()
    prompt, rest = surface.split_initial_prompt(["--yolo", "-m", "k3"])
    assert prompt is None
    assert rest == ["--yolo", "-m", "k3"]
