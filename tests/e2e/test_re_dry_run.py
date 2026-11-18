"""e2e (HATS-2009)

flow:   a maintainer projects the plan of an expression over the candidate library
        and reads the prompt of a bare trait, which the reference path refuses
cmds:
    ai-hats --dry-run-json "hypothesis-intake + worker"
    ai-hats -re --dry-run-json "hypothesis-intake + worker"
    ai-hats -re dry-run "hypothesis-intake + worker" --json
    ai-hats -r maintainer --dry-run-json
    ai-hats -re show-prompt worker
    ai-hats config show-prompt --role worker
expect: without -re the quoted string is the prompt and the role stays the project
        default; under -re the composition names the canonical expression, the prompt
        members in term order with the worker's prose last, the skills with their
        trees and digests, the safety-guard hooks and the fs.remove consent point;
        the trait's prompt prints at exit 0 while the reference exits 2 on the same trait
why:    the two projections are the only readers of the candidate plan until a
        session runs from it; the trait that could not be shown is the measured
        baseline the flat model exists to remove
"""

from __future__ import annotations

import json

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.library]


def _empty_user_home(tmp_project) -> dict[str, str]:
    """Pin ``-re`` off ``~/.ai-hats``; ``clean_env`` drops the inherited home."""
    home = tmp_project.path.parent / "user-home"
    home.mkdir()
    return {"AI_HATS_USER_HOME": str(home)}


def test_default_dry_run_uses_re_and_role_flag_stays_reference(tmp_project) -> None:
    isolated = _empty_user_home(tmp_project)
    expression = "hypothesis-intake + worker"
    config = tmp_project.path / "ai-hats.yaml"
    config.write_text(config.read_text() + "default_role: worker\n")

    prompted = tmp_project.run("--dry-run-json", expression, extra_env=isolated).expect_ok()
    explicit = tmp_project.run("-re", "--dry-run-json", expression, extra_env=isolated).expect_ok()
    reference = tmp_project.run(
        "-r", "maintainer", "--dry-run-json", extra_env=isolated
    ).expect_ok()

    prompted_record = json.loads(prompted.stdout)
    explicit_record = json.loads(explicit.stdout)
    assert prompted_record["role"] == "worker"
    assert expression in prompted_record["launch"]
    assert explicit_record["composition"]["identity"] == expression
    assert prompted_record["composition"] != explicit_record["composition"]
    reference_record = json.loads(reference.stdout)
    assert reference_record["role"] == "maintainer"
    assert reference_record["composition"]["identity"] == "maintainer"
    assert reference_record["composition"].get("dsl") != "re"


def test_dry_run_json_projects_the_candidate_plan(tmp_project) -> None:
    result = tmp_project.run(
        "-re",
        "dry-run",
        "hypothesis-intake + worker",
        "--json",
        extra_env=_empty_user_home(tmp_project),
    ).expect_ok()
    record = json.loads(result.stdout)
    composition = record["composition"]
    assert record["role"] == "hypothesis-intake + worker"
    assert composition["identity"] == "hypothesis-intake + worker"

    body, *named = composition["prompt"]["blocks"]
    members = [m["name"] for m in body["members"]]
    assert body["name"] is None
    assert members[0] == "hypothesis-intake::prompt" and members[-1] == "worker::prompt"
    assert {b["name"] for b in named} == {"PRIORITIES", "RULES"}

    skills = composition["skills"]
    assert [s["name"] for s in skills] == ["skills::safety-guard", "skills::consent-policy"]
    assert skills[0]["path"].endswith("/experimental/core/skills/safety-guard")
    assert len(skills[0]["content_digest"]) == 64
    runtime = composition["hooks"]["runtime"]
    external = composition["hooks"]["external"]
    assert runtime and {hook["at"] for hook in runtime} == {"PreToolUse"}
    assert [(hook["object"], hook["at"]) for hook in external] == [("fs.remove", "critical-path")]

    brought = {t["term"]: t["brought_by"] for t in composition["trace"]}
    assert brought["trait-base"] == "hypothesis-intake"
    assert brought["worker"] == "hypothesis-intake + worker"
    assert brought["skills::safety-guard"] == "trait-base"
    assert brought["skills::consent-policy"] == "trait-base"
    assert record["notes"] == [], "a clean expression over the shipped copy warns about nothing"


def test_show_prompt_prints_a_bare_trait_the_reference_refuses(tmp_project) -> None:
    isolated = _empty_user_home(tmp_project)
    shown = tmp_project.run("-re", "show-prompt", "worker", extra_env=isolated).expect_ok()
    assert shown.stdout.startswith("## WORKER (paired session)")
    # Positive control: the reference path still cannot show a trait (rc=2).
    tmp_project.run("config", "show-prompt", "--role", "worker", extra_env=isolated).expect_exit(2)
