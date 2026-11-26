"""e2e (HATS-2134)

comment-length: allow

flow:   a person passes a positional prompt, and names an expression with -r
cmds:
    ai-hats --dry-run-json maintainer
    ai-hats -r maintainer --dry-run-json
    ai-hats -r maintainer+worker --dry-run-json
    ai-hats -r "dev-python + worker" --dry-run-json
    ai-hats -r maintainer deploy  # no-resolve: provider word, the refusal this flow pins
    ai-hats -r maintainer --dry-run
expect: without -r the word is the prompt on the project role; -r names the
        expression; a plus without spaces reaches its parser; a quoted sum stays
        an expression; a provider word after the expression is still refused
why:    flat launch keeps provider input separate from the expression grammar
"""

# comment-length: allow — catalog flow block for HATS-2134

from __future__ import annotations

import json

import pytest

pytestmark = [pytest.mark.integration]

_GUARD = "is not an ai-hats command"


def _isolated_home(tmp_project) -> dict[str, str]:
    home = tmp_project.path.parent / "user-home"
    home.mkdir(exist_ok=True)
    return {"AI_HATS_USER_HOME": str(home)}


def _record(tmp_project, *args: str) -> dict:
    result = tmp_project.run(*args, timeout=30.0, extra_env=_isolated_home(tmp_project)).expect_ok()
    return json.loads(result.stdout)


def _default_worker(tmp_project) -> None:
    config = tmp_project.path / "ai-hats.yaml"
    config.write_text(config.read_text() + "default_role: worker\n")


def test_a_single_token_is_a_prompt_unless_r_names_the_role(tmp_project) -> None:
    _default_worker(tmp_project)
    plain = _record(tmp_project, "--dry-run-json", "dev-python")
    direct = _record(tmp_project, "-r", "dev-python", "--dry-run-json")

    assert plain["role"] == "worker"
    assert "dev-python" in plain["launch"]
    assert direct["role"] == "dev-python"
    assert direct["composition"]["identity"] == "dev-python"
    assert direct["composition"]["dsl"] == "re"


def test_a_plus_without_spaces_reaches_the_parser_only_under_r(tmp_project) -> None:
    _default_worker(tmp_project)
    refused = tmp_project.run(
        "-r", "dev-python", "deploy", timeout=15.0, extra_env=_isolated_home(tmp_project)
    ).expect_exit(2)
    assert _GUARD in refused.output

    plain = _record(tmp_project, "--dry-run-json", "dev-python+worker")
    assert plain["role"] == "worker"
    assert "dev-python+worker" in plain["launch"]

    result = tmp_project.run(
        "-r",
        "dev-python+worker",
        "--dry-run-json",
        timeout=30.0,
        extra_env=_isolated_home(tmp_project),
    ).expect_exit(2)
    assert _GUARD not in result.output
    assert "separate token" in result.output


def test_a_quoted_sum_is_a_prompt_or_an_expression_by_role_flag(tmp_project) -> None:
    _default_worker(tmp_project)
    expression = "dev-python + worker"
    plain = _record(tmp_project, "--dry-run-json", expression)
    record = _record(tmp_project, "-r", expression, "--dry-run-json")

    assert plain["role"] == "worker"
    assert expression in plain["launch"]
    assert record["role"] == expression
    assert record["composition"]["dsl"] == "re"


def test_the_role_flag_still_dry_runs(tmp_project) -> None:
    shown = tmp_project.run(
        "-r",
        "dev-python",
        "--dry-run",
        timeout=30.0,
        extra_env=_isolated_home(tmp_project),
    ).expect_ok()
    assert "dev-python" in shown.stdout
    assert _GUARD not in shown.output
