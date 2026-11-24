"""e2e (HATS-2158)

flow:   a developer launches grok with a sentence and no role flag
cmds:
    ai-hats -p grok --dry-run-json "давай возьмем задачку"
    ai-hats -re --dry-run-json "давай возьмем задачку"
expect: the sentence is the launch prompt and the role stays the project default;
        removed -re refuses with its migration message
why:    default flat-library mode keeps the provider prompt separate from the
        expression passed with -r
"""

from __future__ import annotations

import json

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.surfaces]

_PROMPT = "давай возьмем задачку"


def _isolated_home(tmp_project) -> dict[str, str]:
    home = tmp_project.path.parent / "user-home"
    home.mkdir()
    return {"AI_HATS_USER_HOME": str(home)}


def test_a_sentence_is_the_prompt_and_re_was_removed(tmp_project) -> None:
    """HATS-2158: the sentence stays on argv; removed -re names its replacement."""
    config = tmp_project.path / "ai-hats.yaml"
    config.write_text(config.read_text() + "default_role: maintainer\n")
    isolated = _isolated_home(tmp_project)

    launched = tmp_project.run(
        "-p", "grok", "--dry-run-json", _PROMPT, extra_env=isolated
    ).expect_ok()
    record = json.loads(launched.stdout)
    assert record["role"] == "maintainer"
    assert record["provider"] == "grok"
    assert _PROMPT in record["launch"]

    refused = tmp_project.run("-re", "--dry-run-json", _PROMPT, extra_env=isolated).expect_exit(2)
    assert "-re was removed" in refused.stdout + refused.stderr
    assert "Traceback" not in refused.stdout + refused.stderr
