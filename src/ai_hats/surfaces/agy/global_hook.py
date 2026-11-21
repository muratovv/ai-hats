"""Session hook dispatcher wiring for the AGY surface."""

from __future__ import annotations

import json
from pathlib import Path

from ai_hats.materialization import MaterializationEntry, describe_write_text

from ..hook_channel import BINDABLE_EVENTS, surface_timeout

#: Invoked by agy 1.5.13+ from ``<sc>/rules/.agents/hooks.json`` on every
#: bindable tool event. Outside an ai-hats session there is no gate to deliver;
#: inside one, an unusable interpreter refuses with exit 2 instead of failing open.
DISPATCHER_COMMAND = (
    'sh -c \'if [ -z "$AI_HATS_SESSION_ID" ]; then exit 0; fi; '
    'if [ ! -x "$AI_HATS_PYTHON" ]; then printf "%s\\n" '
    "\"ai-hats-hook-dispatcher: incomplete dispatcher environment — this session'\"'\"'s "
    'hooks cannot run; restart it" >&2; exit 2; fi; '
    'exec "$AI_HATS_PYTHON" -m ai_hats.surfaces.agy.hook_dispatcher "$@"\' sh'
)


def agy_session_hooks_document() -> dict:
    """Native agy 1.5.13 ``hooks.json`` document for ``<sc>/rules/.agents/hooks.json``."""
    handler = {
        "type": "command",
        "command": DISPATCHER_COMMAND,
        # agy defaults hook timeout to 30s; derive from surface_timeout() so the
        # inner 60s chain deadline fires and reports before agy kills the process.
        "timeout": int(surface_timeout()),
    }
    return {
        "ai-hats": {
            event: [{"matcher": "*", "hooks": [dict(handler)]}] for event in BINDABLE_EVENTS
        }
    }


def plan_session_hooks_config(rules_dir: Path) -> MaterializationEntry:
    """Register the dispatcher in the session's ``--add-dir`` customization root."""
    return describe_write_text(
        rules_dir / ".agents" / "hooks.json",
        json.dumps(agy_session_hooks_document(), indent=2) + "\n",
    )
