"""Default candidate launch and its explicit ``-re`` spelling (ADR-0034 D5):
``dry-run`` and ``show-prompt`` read the candidate plan; explicit ``-r`` keeps
reference processing."""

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


def test_without_re_an_expression_shaped_string_is_the_prompt(project: Path):
    """`-re` is what claims the positional. The same string without it is the prompt."""
    config = project / PROJECT_CONFIG
    config.write_text(config.read_text() + "library:\n  default: alpha\n")
    prompt = "alpha + bare"
    runner = CliRunner()

    plain = runner.invoke(main, ["--dry-run-json", prompt])
    explicit = runner.invoke(main, ["-re", "--dry-run-json", prompt])

    assert plain.exit_code == 0, plain.output
    assert explicit.exit_code == 0, explicit.output
    plain_record = json.loads(plain.output)
    explicit_record = json.loads(explicit.output)
    assert plain_record["role"] == "alpha"
    assert prompt in plain_record["launch"]
    assert explicit_record["composition"]["identity"] == prompt
    assert plain_record["composition"] != explicit_record["composition"]


def test_dry_run_json_projects_the_candidate_record(project: Path):
    result = CliRunner().invoke(main, ["-re", "dry-run", "alpha + bare", "--json"])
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
    text = CliRunner().invoke(main, ["-re", "dry-run", "alpha"])
    assert text.exit_code == 0, text.output
    assert text.output.startswith("role      alpha -> claude   run_mode=hitl\n")
    assert "checks\n  (none bound)" in text.output
    full = CliRunner().invoke(main, ["-re", "dry-run", "alpha", "--full"])
    assert full.exit_code == 0, full.output
    assert "ALPHA\n" in full.output and "ALPHA\n" not in text.output


def test_show_prompt_prints_the_prompt_bytes(project: Path):
    result = CliRunner().invoke(main, ["-re", "show-prompt", "alpha + bare"])
    assert result.exit_code == 0, result.output
    assert result.output.startswith("ALPHA\n"), "the plan's prompt.text, as config show-prompt"
    assert "BARE\n" in result.output and "## RULES" in result.output


def test_a_processing_refusal_renders_friendly(project: Path):
    for args in (["dry-run", "alpha + nope"], ["show-prompt", "alpha - nope"]):
        result = CliRunner().invoke(main, ["-re", *args])
        assert result.exit_code == 2, result.output
        assert "Error: unknown name 'nope'" in result.output
        assert "Traceback" not in result.output


def test_a_processing_warning_reaches_the_notes_and_stderr(project: Path):
    runner = CliRunner()
    shown = runner.invoke(main, ["-re", "dry-run", "tool + alpha", "--json"])
    assert shown.exit_code == 0, shown.output
    notes = json.loads(shown.output)["notes"]
    assert any("first body prompt, alpha::prompt, comes through term 2" in n for n in notes)
    printed = runner.invoke(main, ["-re", "show-prompt", "tool + alpha"])
    assert printed.exit_code == 0, printed.output
    assert "WARN: the first body prompt, alpha::prompt, comes through term 2" in printed.output


def test_the_projections_refuse_without_the_flag():
    runner = CliRunner()
    result = runner.invoke(main, ["dry-run", "alpha"])
    assert result.exit_code == 2
    assert "runs under -re" in result.output and "ai-hats --dry-run -r <role>" in result.output
    result = runner.invoke(main, ["show-prompt", "alpha"])
    assert result.exit_code == 2
    assert "ai-hats config show-prompt --role <role>" in result.output


def test_a_single_token_expression_matches_the_escaped_launch(project: Path):
    """`-re` and `-re --` take the same expression. Without `-re` the word is the prompt."""
    config = project / PROJECT_CONFIG
    config.write_text(config.read_text() + "library:\n  default: bare\n")
    runner = CliRunner()
    plain = runner.invoke(main, ["--dry-run-json", "alpha"])
    direct = runner.invoke(main, ["-re", "--dry-run-json", "alpha"])
    escaped = runner.invoke(main, ["-re", "--dry-run-json", "--", "alpha"])
    assert plain.exit_code == 0, plain.output
    assert direct.exit_code == 0, direct.output
    assert escaped.exit_code == 0, escaped.output
    assert "not an ai-hats command" not in plain.output
    plain_record = json.loads(plain.output)
    assert plain_record["role"] == "bare"
    assert "alpha" in plain_record["launch"]
    left = json.loads(direct.output)
    assert left == json.loads(escaped.output)
    assert left["role"] == "alpha"
    assert left["composition"]["identity"] == "alpha"
    assert left["composition"]["dsl"] == "re"


def _with_default(project: Path) -> None:
    config = project / PROJECT_CONFIG
    config.write_text(config.read_text() + "library:\n  default: alpha\n")


def test_a_prose_prompt_stays_on_the_default_role(project: Path):
    """A sentence is the provider prompt. Default mode still launches on library.default."""
    _with_default(project)
    prompt = "давай возьмем задачку HATS-2153"

    result = CliRunner().invoke(main, ["-p", "grok", "--dry-run-json", prompt])

    assert result.exit_code == 0, result.output
    record = json.loads(result.output)
    assert record["role"] == "alpha"
    assert record["provider"] == "grok"
    assert prompt in record["launch"]
    assert "is not a name" not in result.output


def test_an_english_sentence_is_a_prompt_too(project: Path):
    """The documented one-argument prose shape stays a prompt, including a glued `+`."""
    _with_default(project)
    prompt = "fix the C++ bug in cli.py"

    result = CliRunner().invoke(main, ["--dry-run-json", prompt])

    assert result.exit_code == 0, result.output
    record = json.loads(result.output)
    assert record["role"] == "alpha"
    assert prompt in record["launch"]


def test_without_re_every_positional_is_the_prompt(project: Path):
    """A name-shaped word is the prompt too, unless `-re` claims it."""
    _with_default(project)

    plain = CliRunner().invoke(main, ["--dry-run-json", "bare", "fix the bug"])
    claimed = CliRunner().invoke(main, ["-re", "--dry-run-json", "bare", "fix the bug"])

    assert plain.exit_code == 0, plain.output
    plain_record = json.loads(plain.output)
    assert plain_record["role"] == "alpha"
    assert "bare" in plain_record["launch"] and "fix the bug" in plain_record["launch"]
    assert claimed.exit_code == 0, claimed.output
    claimed_record = json.loads(claimed.output)
    assert claimed_record["role"] == "bare"
    assert "fix the bug" in claimed_record["launch"]


def test_explicit_re_still_rejects_a_sentence(project: Path):
    """`-re` means the leftover is the expression, so prose is a grammar error."""
    _with_default(project)

    result = CliRunner().invoke(main, ["-re", "--dry-run-json", "давай возьмем задачку"])

    assert result.exit_code == 2, result.output
    assert "is not a name" in result.output


def test_a_glued_plus_without_re_is_the_prompt(project: Path):
    """`alpha+bare` without `-re` is the prompt. The parser sees it only under `-re`."""
    _with_default(project)

    result = CliRunner().invoke(main, ["--dry-run-json", "alpha+bare"])

    assert result.exit_code == 0, result.output
    record = json.loads(result.output)
    assert record["role"] == "alpha"
    assert "alpha+bare" in record["launch"]


def test_a_plus_without_spaces_reaches_the_expression_parser(project: Path):
    """One word with `+` is an expression. The parser asks for spaces around it."""
    runner = CliRunner()
    direct = runner.invoke(main, ["-re", "--dry-run-json", "alpha+bare"])
    escaped = runner.invoke(main, ["-re", "--dry-run-json", "--", "alpha+bare"])
    for result in (direct, escaped):
        assert result.exit_code == 2, result.output
        assert "not an ai-hats command" not in result.output
        assert "separate token" in result.output


def test_a_bare_flag_dry_run_is_the_candidate_record(project: Path):
    result = CliRunner().invoke(main, ["-re", "--dry-run-json", "alpha + bare"])
    assert result.exit_code == 0, result.output
    record = json.loads(result.output)
    assert record["composition"]["identity"] == "alpha + bare"
    assert record["composition"]["dsl"] == "re"
    assert record["composition"]["hooks"] == {"runtime": [], "external": []}


def test_re_combined_with_a_role_is_refused(project: Path):
    result = CliRunner().invoke(main, ["-re", "-r", "alpha"])
    assert result.exit_code == 2, result.output
    assert "-re" in result.output and "-r" in result.output


def test_default_and_re_without_an_expression_use_active(project: Path):
    config = project / PROJECT_CONFIG
    config.write_text(config.read_text() + "library:\n  default: alpha\n")
    local = project / ".agent" / "ai-hats" / "local.yaml"
    local.parent.mkdir(parents=True)
    local.write_text("active: bare\n")

    for args in (["--dry-run-json"], ["-re", "--dry-run-json"]):
        result = CliRunner().invoke(main, args)
        assert result.exit_code == 0, result.output
        record = json.loads(result.output)
        assert record["role"] == "bare"
        assert record["composition"]["dsl"] == "re"


def test_agent_dry_run_under_re_matches_the_hitl_record(project: Path):
    runner = CliRunner()
    hitl = runner.invoke(main, ["-re", "dry-run", "alpha + bare", "--json"])
    agent = runner.invoke(main, ["-re", "agent", "alpha + bare", "--dry-run", "--json"])
    assert hitl.exit_code == 0, hitl.output
    assert agent.exit_code == 0, agent.output
    assert json.loads(hitl.output)["composition"] == json.loads(agent.output)["composition"]


def test_list_tokens_under_re_prices_the_candidate_plan(project: Path):
    from ai_hats.composition_seam import build_preview_payload
    from ai_hats.costs import analyze_plan

    plan = build_preview_payload(project, role="alpha", experimental=True).plan
    total = f"{analyze_plan(plan, exact=False).total_tokens:,}"
    result = CliRunner().invoke(main, ["-re", "list", "tokens", "alpha", "--approx"])
    assert result.exit_code == 0, result.output
    assert total in result.output


def test_the_reference_role_flag_is_untouched(project: Path):
    """``-r`` still reads a role name, and only the exact ``-re`` is the flag:
    ``-repo`` is ``-r epo``, refused as a role by the reference path."""
    for argv, role in (
        (["-r", "nope", "--dry-run"], "nope"),
        (["-rnope", "--dry-run"], "nope"),
        (["--role", "nope", "--dry-run"], "nope"),
        (["-repo", "--dry-run"], "epo"),
    ):
        result = CliRunner().invoke(main, argv)
        assert result.exit_code == 2, result.output
        assert f"Role '{role}' not found" in result.output, result.output
    assert "-re" in CliRunner().invoke(main, ["--help"]).output
