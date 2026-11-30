"""e2e (HATS-2009)

flow:   a maintainer keeps a positional prompt on the project role, projects an
        expression with -r, and reads the prompt of a bare trait
cmds:
    ai-hats --dry-run-json "hypothesis-intake + worker"
    ai-hats -r "hypothesis-intake + worker" --dry-run-json
    ai-hats dry-run "hypothesis-intake + worker" --json
    ai-hats -r maintainer --dry-run-json
    ai-hats show-prompt worker
    ai-hats config show-prompt --role worker
    ai-hats --dry-run-json
expect: without -r the quoted string is the prompt and the role stays the project
        default; under -r the composition names the canonical expression, the prompt
        members in term order with the worker's prose last, the skills with their
        trees and digests, the safety-guard hooks and the fs.remove consent point;
        the trait's prompt prints at exit 0 on both flat projections; a no-role
        dry-run exits 2 with the `ai-hats -r "<expr>"` recovery hint
why:    the two projections read the same flat plan while the launch keeps the
        provider prompt separate from its role expression
"""

from __future__ import annotations

import json

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.library]


def _empty_user_home(tmp_project) -> dict[str, str]:
    """Pin the launch off ``~/.ai-hats``; ``clean_env`` drops the inherited home."""
    home = tmp_project.path.parent / "user-home"
    home.mkdir()
    return {"AI_HATS_USER_HOME": str(home)}


def test_positional_prompt_and_role_expression_stay_separate(tmp_project) -> None:
    isolated = _empty_user_home(tmp_project)
    expression = "hypothesis-intake + worker"
    config = tmp_project.path / "ai-hats.yaml"
    config.write_text(config.read_text() + "default_role: worker\n")

    prompted = tmp_project.run("--dry-run-json", expression, extra_env=isolated).expect_ok()
    explicit = tmp_project.run("-r", expression, "--dry-run-json", extra_env=isolated).expect_ok()
    dev_python = tmp_project.run(
        "-r", "dev-python", "--dry-run-json", extra_env=isolated
    ).expect_ok()

    prompted_record = json.loads(prompted.stdout)
    explicit_record = json.loads(explicit.stdout)
    assert prompted_record["role"] == "worker"
    assert expression in prompted_record["launch"]
    assert explicit_record["composition"]["identity"] == expression
    assert prompted_record["composition"] != explicit_record["composition"]
    dev_python_record = json.loads(dev_python.stdout)
    assert dev_python_record["role"] == "dev-python"
    assert dev_python_record["composition"]["identity"] == "dev-python"
    assert dev_python_record["composition"].get("dsl") == "re"


def test_dry_run_json_projects_the_candidate_plan(tmp_project) -> None:
    expr = "hypothesis-intake + trait-base + worker"
    result = tmp_project.run(
        "dry-run",
        expr,
        "--json",
        extra_env=_empty_user_home(tmp_project),
    ).expect_ok()
    record = json.loads(result.stdout)
    composition = record["composition"]
    assert record["role"] == expr
    assert composition["identity"] == expr

    body, *named = composition["prompt"]["blocks"]
    members = [m["name"] for m in body["members"]]
    assert body["name"] is None
    assert members[0] == "hypothesis-intake::prompt" and members[-1] == "worker::prompt"
    assert {b["name"] for b in named} == {"PRIORITIES", "RULES"}

    skills = composition["skills"]
    assert [s["name"] for s in skills] == ["skills::consent-policy"]
    assert skills[0]["path"].endswith("/core/skills/consent-policy")
    assert len(skills[0]["content_digest"]) == 64
    runtime = composition["hooks"]["runtime"]
    external = composition["hooks"]["external"]
    assert runtime and {hook["at"] for hook in runtime} == {"PreToolUse"}
    assert any(
        hook["run"]["path"].endswith("/core/hooks/safety-guard/hooks/safety_gate.py")
        for hook in runtime
    )
    assert [(hook["object"], hook["at"]) for hook in external] == [("fs.remove", "critical-path")]

    brought = {t["term"]: t["brought_by"] for t in composition["trace"]}
    assert brought["trait-base"] == expr
    assert brought["safety-block"] == "trait-base"
    assert brought["worker"] == expr
    assert "skills::safety-guard" not in brought
    assert brought["hooks::safety-guard::safety_gate"] == "safety-block"
    assert brought["skills::consent-policy"] == "safety-block"
    assert record["notes"] == [], "a clean expression over the shipped copy warns about nothing"


def test_show_prompt_prints_a_bare_trait(tmp_project) -> None:
    isolated = _empty_user_home(tmp_project)
    shown = tmp_project.run("show-prompt", "worker", extra_env=isolated).expect_ok()
    assert shown.stdout.startswith("## WORKER (paired session)")
    config = tmp_project.run(
        "config", "show-prompt", "--role", "worker", extra_env=isolated
    ).expect_ok()
    assert config.stdout.startswith("## WORKER (paired session)")


def test_no_role_dry_run_points_at_dash_r_expression(tmp_project) -> None:
    """When no role is configured, the recovery hint names `-r`, not a positional prompt."""
    isolated = _empty_user_home(tmp_project)
    refused = tmp_project.run("--dry-run-json", extra_env=isolated).expect_exit(2)
    output = refused.stdout + refused.stderr
    assert 'ai-hats -r "<expr>"' in output
    assert 'ai-hats "<expr>"' not in output
