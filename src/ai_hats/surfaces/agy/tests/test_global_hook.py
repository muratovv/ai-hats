"""Session hook dispatcher config planned inside the session root (no home escape)."""

from __future__ import annotations

import json
from pathlib import Path

from ai_hats.materialization import WriteKind
from ai_hats.session_artifacts import RunMode, SessionPolicy
from ai_hats.surfaces.agy.global_hook import (
    DISPATCHER_COMMAND,
    agy_session_hooks_document,
    plan_session_hooks_config,
)
from ai_hats.surfaces.plan import (
    CompositionPlan,
    Hooks,
    Launch,
    MaterializationPlan,
    Prompt,
    PromptBlock,
    PromptMember,
    apply,
    validate,
)


def _plan_with(entry, root: Path) -> MaterializationPlan:
    composition = CompositionPlan(
        identity="r",
        prompt=Prompt((PromptBlock(None, (PromptMember("r::prompt", "# r\n", None),)),)),
        skills=(),
        hooks=Hooks((), ()),
        trace=(),
    )
    return MaterializationPlan(
        composition=composition,
        prompt=composition.prompt,
        surface="agy",
        run_mode=RunMode.HITL,
        policy=SessionPolicy(),
        root=root,
        entries=(entry,),
        env={},
        launch=Launch(args=(), sdk_options=None),
    )


def test_session_hooks_config_uses_agy_15_named_schema(tmp_path: Path):
    from ai_hats.surfaces.hook_channel import BINDABLE_EVENTS, resolve_hook_timeout, surface_timeout

    root = tmp_path / "sessions" / "s"
    rules_dir = root / "rules"
    entry = plan_session_hooks_config(rules_dir)

    assert entry.kind is WriteKind.WRITE_TEXT
    assert entry.target == rules_dir / ".agents" / "hooks.json"
    assert not entry.escape

    plan = _plan_with(entry, root)
    validate(plan)
    assert apply(plan).changed is True
    assert apply(plan).changed is False

    doc = json.loads(entry.target.read_text(encoding="utf-8"))
    assert doc == agy_session_hooks_document()
    spec = doc["ai-hats"]
    assert set(spec) == set(BINDABLE_EVENTS), "only bindable events; agy loads user hooks natively"
    expected_timeout = int(surface_timeout())
    assert expected_timeout > resolve_hook_timeout()
    expected_handler = {
        "type": "command",
        "command": DISPATCHER_COMMAND,
        "timeout": expected_timeout,
    }
    assert spec["PreToolUse"] == [{"matcher": "*", "hooks": [expected_handler]}]
    assert spec["PostToolUse"] == [{"matcher": "*", "hooks": [expected_handler]}]
