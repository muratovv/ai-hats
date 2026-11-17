"""Flat-library launch (ADR-0034 D5): a bare invocation and ``-r`` both read
the candidate plan. ``dry-run`` and ``show-prompt`` do not need a flag.
``-re`` is a usage error and does not build a plan."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from ai_hats.cli import main
from ai_hats.models import ProjectConfig
from ai_hats.paths import PROJECT_CONFIG
from tests._flat_library import write_root


@pytest.fixture
def project(tmp_path: Path, monkeypatch) -> Path:
    proj = tmp_path / "proj"
    proj.mkdir()
    ProjectConfig(provider="claude", library_paths=[]).save(proj / PROJECT_CONFIG)
    write_root(proj / "libraries" / "experimental")
    monkeypatch.chdir(proj)
    monkeypatch.setenv("AI_HATS_NO_UPDATE_CHECK", "1")
    return proj


def _removed(result) -> None:
    """``-re`` exits 2 with the removal message and does not print a plan."""
    assert result.exit_code == 2, result.output
    assert "-re was removed" in result.output
    assert not result.stdout.lstrip().startswith("{")


def _with_default(project: Path) -> None:
    config = project / PROJECT_CONFIG
    config.write_text(config.read_text() + "library:\n  default: alpha\n")


def test_default_launch_uses_the_project_role_on_every_harness(project: Path):
    """A silent launch takes the project role on every harness, not only one of them."""
    import yaml

    from ai_hats.surface_registry import surface_names

    config = project / PROJECT_CONFIG
    raw = yaml.safe_load(config.read_text())
    raw["default_role"] = "alpha"
    raw["active_role"] = "bare"
    config.write_text(yaml.safe_dump(raw))

    names = sorted(surface_names())
    assert "kimi" in names and len(names) > 1
    for name in names:
        result = CliRunner().invoke(main, ["-p", name, "--dry-run-json"])
        assert result.exit_code == 0, (name, result.output)
        record = json.loads(result.output)
        assert record["role"] == "bare", name
        assert record["provider"] == name
        assert record["composition"]["dsl"] == "re"


def test_default_dry_run_uses_the_library_default_candidate(project: Path):
    config = project / PROJECT_CONFIG
    config.write_text(config.read_text() + "library:\n  default: alpha\n")

    result = CliRunner().invoke(main, ["--dry-run-json"])

    assert result.exit_code == 0, result.output
    record = json.loads(result.output)
    assert record["role"] == "alpha"
    assert record["composition"]["dsl"] == "re"


def test_positional_prompt_and_role_expression_stay_separate(project: Path):
    """Without ``-r`` a positional is the prompt; ``-r`` names the expression."""
    config = project / PROJECT_CONFIG
    config.write_text(config.read_text() + "library:\n  default: alpha\n")
    prompt = "alpha + bare"
    runner = CliRunner()

    plain = runner.invoke(main, ["--dry-run-json", prompt])
    flagged = runner.invoke(main, ["-r", prompt, "--dry-run-json"])

    assert plain.exit_code == 0, plain.output
    assert flagged.exit_code == 0, flagged.output
    plain_record = json.loads(plain.output)
    flagged_record = json.loads(flagged.output)
    assert plain_record["role"] == "alpha"
    assert prompt in plain_record["launch"]
    assert flagged_record["composition"]["identity"] == prompt
    assert plain_record["composition"] != flagged_record["composition"]
    _removed(runner.invoke(main, ["-re", "--dry-run-json", prompt]))


def test_dry_run_json_projects_the_candidate_record(project: Path):
    result = CliRunner().invoke(main, ["dry-run", "alpha + bare", "--json"])
    assert result.exit_code == 0, result.output
    record = json.loads(result.output)
    assert record["role"] == "alpha + bare"
    assert record["composition"]["identity"] == "alpha + bare"
    assert [m["name"] for m in record["composition"]["prompt"]["blocks"][0]["members"]] == [
        "alpha::prompt",
        "shared::prompt",
        "bare::prompt",
    ]
    assert [s["name"] for s in record["composition"]["skills"]] == ["skills::tool"]
    assert record["composition"]["hooks"] == {"runtime": [], "external": []}


def test_dry_run_text_and_json_are_one_record(project: Path):
    text = CliRunner().invoke(main, ["dry-run", "alpha"])
    assert text.exit_code == 0, text.output
    assert text.output.startswith("role      alpha -> claude   run_mode=hitl\n")
    assert "checks\n  (none bound)" in text.output
    full = CliRunner().invoke(main, ["dry-run", "alpha", "--full"])
    assert full.exit_code == 0, full.output
    assert "ALPHA\n" in full.output and "ALPHA\n" not in text.output


def test_show_prompt_prints_the_prompt_bytes(project: Path):
    result = CliRunner().invoke(main, ["show-prompt", "alpha + bare"])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("ALPHA\n"), "the plan's prompt.text, as config show-prompt"
    assert "BARE\n" in result.output and "## RULES" in result.output


def test_a_processing_refusal_renders_friendly(project: Path):
    for args in (["dry-run", "alpha + nope"], ["show-prompt", "alpha - nope"]):
        result = CliRunner().invoke(main, args)
        assert result.exit_code == 2, result.output
        assert "unknown name 'nope'" in result.output
        assert "Role 'nope' not found" not in result.output
        assert "Traceback" not in result.output


def test_a_processing_warning_reaches_the_notes_and_stderr(project: Path):
    runner = CliRunner()
    shown = runner.invoke(main, ["dry-run", "tool + alpha", "--json"])
    assert shown.exit_code == 0, shown.output
    notes = json.loads(shown.output)["notes"]
    assert any("first body prompt, alpha::prompt, comes through term 2" in n for n in notes)
    printed = runner.invoke(main, ["show-prompt", "tool + alpha"])
    assert printed.exit_code == 0, printed.output
    assert "WARN: the first body prompt, alpha::prompt, comes through term 2" in printed.output


def test_projections_do_not_require_a_flag(project: Path):
    dry = CliRunner().invoke(main, ["dry-run", "alpha"])
    assert dry.exit_code == 0, dry.output
    assert "runs under -re" not in dry.output
    assert dry.output.startswith("role      alpha -> claude   run_mode=hitl\n")
    shown = CliRunner().invoke(main, ["show-prompt", "alpha"])
    assert shown.exit_code == 0, shown.output
    assert shown.output.startswith("ALPHA\n")


def test_a_single_token_is_a_prompt_unless_r_names_the_role(project: Path):
    """Without ``-r`` the word is a prompt; ``-r`` takes the role expression."""
    config = project / PROJECT_CONFIG
    config.write_text(config.read_text() + "library:\n  default: bare\n")
    runner = CliRunner()
    plain = runner.invoke(main, ["--dry-run-json", "alpha"])
    escaped = runner.invoke(main, ["--dry-run-json", "--", "alpha"])
    flagged = runner.invoke(main, ["-r", "alpha", "--dry-run-json"])

    assert plain.exit_code == 0, plain.output
    assert escaped.exit_code == 0, escaped.output
    assert flagged.exit_code == 0, flagged.output
    for result in (plain, escaped):
        record = json.loads(result.output)
        assert record["role"] == "bare"
        assert "alpha" in record["launch"]
        assert "not an ai-hats command" not in result.output
    left = json.loads(flagged.output)
    assert left["role"] == "alpha"
    assert left["composition"]["identity"] == "alpha"
    assert left["composition"]["dsl"] == "re"


def test_a_plus_without_spaces_reaches_the_expression_parser_only_under_r(project: Path):
    """Without ``-r`` the token is a prompt; under ``-r`` the parser sees it."""
    config = project / PROJECT_CONFIG
    config.write_text(config.read_text() + "library:\n  default: alpha\n")
    runner = CliRunner()
    plain = runner.invoke(main, ["--dry-run-json", "alpha+bare"])
    escaped = runner.invoke(main, ["--dry-run-json", "--", "alpha+bare"])
    for result in (plain, escaped):
        assert result.exit_code == 0, result.output
        record = json.loads(result.output)
        assert record["role"] == "alpha"
        assert "alpha+bare" in record["launch"]

    flagged = runner.invoke(main, ["-r", "alpha+bare", "--dry-run-json"])
    assert flagged.exit_code == 2, flagged.output
    assert "not an ai-hats command" not in flagged.output
    assert "separate token" in flagged.output


def test_a_prose_prompt_stays_on_the_default_role(project: Path):
    _with_default(project)
    prompt = "давай возьмем задачку HATS-2153"

    result = CliRunner().invoke(main, ["-p", "grok", "--dry-run-json", prompt])

    assert result.exit_code == 0, result.output
    record = json.loads(result.output)
    assert record["role"] == "alpha"
    assert record["provider"] == "grok"
    assert prompt in record["launch"]


def test_without_r_every_positional_is_the_prompt(project: Path):
    _with_default(project)

    result = CliRunner().invoke(main, ["--dry-run-json", "bare", "fix the bug"])

    assert result.exit_code == 0, result.output
    record = json.loads(result.output)
    assert record["role"] == "alpha"
    assert "bare" in record["launch"] and "fix the bug" in record["launch"]


@pytest.mark.parametrize(
    "argv",
    [
        ["-re", "--dry-run-json", "alpha + bare"],
        ["-re", "dry-run", "alpha", "--json"],
        ["-re", "show-prompt", "alpha"],
        ["-re", "list", "tokens", "alpha", "--approx"],
        ["-re", "-r", "alpha"],
        ["-re", "agent", "alpha", "--dry-run", "--json"],
    ],
)
def test_re_was_removed(argv: list[str]):
    _removed(CliRunner().invoke(main, argv))


def test_default_without_an_expression_uses_active(project: Path):
    config = project / PROJECT_CONFIG
    config.write_text(config.read_text() + "library:\n  default: alpha\n")
    local = project / ".agent" / "ai-hats" / "local.yaml"
    local.parent.mkdir(parents=True)
    local.write_text("active: bare\n")

    result = CliRunner().invoke(main, ["--dry-run-json"])
    assert result.exit_code == 0, result.output
    record = json.loads(result.output)
    assert record["role"] == "bare"
    assert record["composition"]["dsl"] == "re"
    _removed(CliRunner().invoke(main, ["-re", "--dry-run-json"]))


def test_agent_dry_run_matches_the_hitl_record(project: Path):
    runner = CliRunner()
    hitl = runner.invoke(main, ["dry-run", "alpha + bare", "--json"])
    agent = runner.invoke(main, ["agent", "alpha + bare", "--dry-run", "--json"])
    assert hitl.exit_code == 0, hitl.output
    assert agent.exit_code == 0, agent.output
    assert json.loads(hitl.output)["composition"] == json.loads(agent.output)["composition"]


def test_list_tokens_prices_the_candidate_plan(project: Path):
    from ai_hats.composition_seam import build_preview_payload
    from ai_hats.costs import analyze_plan

    plan = build_preview_payload(project, role="alpha", experimental=True).plan
    total = f"{analyze_plan(plan, exact=False).total_tokens:,}"
    result = CliRunner().invoke(main, ["list", "tokens", "alpha", "--approx"])
    assert result.exit_code == 0, result.output
    assert total in result.output


def test_an_unknown_role_lists_available_roles(project: Path):
    """``-r`` names an expression. An unknown one is ``RoleNotFoundError``.

    ``-repo`` is ``-r epo``, not a flag of its own. ``-re`` stays on ``--help``
    so a leftover invocation is an error, not a prompt.
    """
    for argv, role in (
        (["-r", "nope", "--dry-run"], "nope"),
        (["-rnope", "--dry-run"], "nope"),
        (["--role", "nope", "--dry-run"], "nope"),
        (["-repo", "--dry-run"], "epo"),
    ):
        result = CliRunner().invoke(main, argv)
        assert result.exit_code == 2, result.output
        assert f"Role '{role}' not found" in result.output, result.output
        assert "Available roles:" in result.output
    assert "-re" in CliRunner().invoke(main, ["--help"]).output
