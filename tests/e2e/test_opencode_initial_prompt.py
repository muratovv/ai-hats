"""e2e (HATS-2176)

flow:   a developer wraps OpenCode with a long UTF-8 positional prompt
cmds:
    ai-hats --dry-run-json -r assistant -p opencode "<long UTF-8 prompt>"
expect: the real CLI projects launch argv with the exact text after --prompt
why:    treating the positional as a possible directory made os.stat reject
        long prompts before OpenCode could start
"""

from __future__ import annotations

import json

import pytest

pytestmark = [pytest.mark.integration, pytest.mark.surfaces]


def test_long_utf8_positional_becomes_prompt(tmp_project) -> None:
    prompt = "Ничего не делай, ответь OK. " + "проверка " * 40

    result = tmp_project.run(
        "--dry-run-json", "-r", "assistant", "-p", "opencode", prompt
    ).expect_ok()

    launch = json.loads(result.stdout)["launch"]
    assert launch[launch.index("--prompt") + 1] == prompt
