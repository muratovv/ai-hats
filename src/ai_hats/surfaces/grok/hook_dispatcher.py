"""Run composed ai-hats hooks for native grok hook events.

The reply is Claude's ``hookSpecificOutput`` document and the status is 0.
Exit 2 is grok's own hard deny and it overrides the document, dropping
``updatedInput`` and ``additionalContext`` — the shim uses it only when no
gate can be consulted at all. A late PostToolUse refusal is reduced to a
nudge before it is said, because grok cannot cancel a call that already ran.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Mapping

from ai_hats.env import ENV_AI_HATS_DIR, ENV_RUN_MODE, ENV_RUN_MODE_HITL, ENV_SESSION_CACHE_DIR
from ai_hats_observe.trace import ENV_SESSION_ID

from ..hook_dispatch import inside_session_mirror
from ..hook_channel import (
    ChainDecision,
    ChainVerdict,
    Dialect,
    HookEvent,
    HookRow,
    project_dir_from,
    reduce_to,
    relay_stderr,
    run_chain,
    undeliverable,
    worded,
)
from .claude_hook_adapter import payload_drift_notes, to_claude_hook_calls
from .profile import PROFILE


class _ManifestError(RuntimeError):
    pass


def _resolved(value: str) -> Path:
    return Path(value).expanduser().resolve()


def _load_manifest(environ: Mapping[str, str]) -> dict:
    session_id = environ.get(ENV_SESSION_ID, "")
    hats_dir = environ.get(ENV_AI_HATS_DIR, "")
    cache_dir = environ.get(ENV_SESSION_CACHE_DIR, "")
    if not session_id or not hats_dir or not cache_dir:
        raise _ManifestError(
            "incomplete hook identity: AI_HATS_SESSION_ID, AI_HATS_DIR, and "
            "AI_HATS_SESSION_CACHE_DIR are required"
        )
    path = Path(cache_dir) / "hooks.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise _ManifestError(f"cannot read session hook manifest {path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("version") != 1:
        raise _ManifestError(f"unsupported hook manifest at {path}")
    identity = data.get("session")
    if not isinstance(identity, dict):
        raise _ManifestError(f"hook manifest at {path} carries no session identity")
    if identity.get("id") != session_id:
        raise _ManifestError(
            f"session identity mismatch: env={session_id!r}, manifest={identity.get('id')!r}"
        )
    manifest_hats_dir = identity.get("ai_hats_dir")
    if not isinstance(manifest_hats_dir, str) or _resolved(manifest_hats_dir) != _resolved(
        hats_dir
    ):
        raise _ManifestError("manifest AI_HATS_DIR does not match the launcher")
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        raise _ManifestError(f"hook manifest at {path} carries no hooks mapping")
    for event, rows in hooks.items():
        if not isinstance(rows, list):
            raise _ManifestError(f"hook rows for {event!r} are {type(rows).__name__}, not a list")

    declared = PROFILE.skills_root(Path(cache_dir))
    if declared is None:
        raise _ManifestError(f"{PROFILE.label} declares no session skills mirror")
    skills_root = _resolved(str(declared))
    for entries in hooks.values():
        for entry in entries:
            if not isinstance(entry, dict) or not isinstance(entry.get("command"), str):
                continue
            command = _resolved(entry["command"])
            if not inside_session_mirror(
                command, skills_root, _resolved(str(Path(cache_dir) / "hooks"))
            ):
                raise _ManifestError(f"hook command escapes the session skills mirror: {command}")
            if not command.is_file() or not os.access(command, os.X_OK):
                raise _ManifestError(f"hook command is not an executable session file: {command}")
            entry["command"] = str(command)
    return data


def _rows(manifest: dict, event: HookEvent) -> list[HookRow]:
    raw = manifest["hooks"].get(event.value, [])
    if not isinstance(raw, list):
        raise _ManifestError(f"hook rows for {event.value!r} are {type(raw).__name__}, not a list")
    rows: list[HookRow] = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise _ManifestError(f"hook entry is {type(entry).__name__}, not an object")
        command = entry.get("command")
        if not isinstance(command, str) or not command:
            raise _ManifestError(f"malformed hook entry: {entry.get('tag', '<untagged>')}")
        rows.append(
            HookRow(
                command=Path(command),
                matcher=str(entry.get("matcher", "")),
                tag=str(entry.get("tag") or command),
            )
        )
    return rows


def _emit(verdict: ChainVerdict, native_event: str) -> None:
    spoken: dict[str, object] = {"hookEventName": native_event}
    if verdict.decision is not ChainDecision.ALLOW:
        spoken["permissionDecision"] = verdict.decision.value
        spoken["permissionDecisionReason"] = worded(verdict)
    if verdict.updated_input is not None:
        spoken["updatedInput"] = verdict.updated_input
    if verdict.nudges:
        spoken["additionalContext"] = "\n".join(nudge.text for nudge in verdict.nudges)
    if len(spoken) > 1:
        sys.stdout.write(json.dumps({"hookSpecificOutput": spoken}) + "\n")
    if verdict.decision is ChainDecision.DENY:
        sys.stderr.write(worded(verdict) + "\n")


def _speaks() -> Dialect:
    if os.environ.get(ENV_RUN_MODE) == ENV_RUN_MODE_HITL:
        return replace(PROFILE.speaks, can_ask_with_ticket=True)
    return PROFILE.speaks


def _reply(raw: ChainVerdict, native_event: str) -> int:
    verdict = reduce_to(_speaks(), raw)
    relay_stderr(verdict)
    _emit(verdict, native_event)
    return 0


def _undeliverable(reason: str, native_event: str, event: HookEvent | None) -> int:
    verdict = undeliverable(
        f"ai-hats-grok-hook: {reason}",
        event=event,
        project_dir=project_dir_from(os.environ),
    )
    return _reply(verdict, native_event)


def dispatch_hook(event: str, *, stdin=None) -> int:
    """Run the composed chain for one grok event. The exit code stays 0."""
    bound = HookEvent.parse(event)
    if bound is None:
        sys.stderr.write(f"ai-hats-grok-hook: unsupported event: {event}\n")
        return 0
    source = stdin if stdin is not None else sys.stdin
    try:
        payload = json.loads(source.read())
    except (OSError, ValueError) as exc:
        return _undeliverable(f"invalid payload: {exc}", event, bound)
    if not isinstance(payload, dict):
        return _undeliverable("payload is not an object", event, bound)
    for note in payload_drift_notes(payload):
        sys.stderr.write(f"ai-hats-grok-hook: payload drift: {note}\n")
    try:
        rows = _rows(_load_manifest(os.environ), bound)
    except _ManifestError as exc:
        return _undeliverable(str(exc), event, bound)
    return _reply(
        run_chain(
            PROFILE,
            event=bound,
            rows=rows,
            calls=to_claude_hook_calls(payload, event),
            project_dir=project_dir_from(os.environ),
        ),
        event,
    )


def main() -> None:
    if len(sys.argv) != 2:
        sys.stderr.write("usage: python -m ai_hats.surfaces.grok.hook_dispatcher EVENT\n")
        raise SystemExit(2)
    raise SystemExit(dispatch_hook(sys.argv[1]))


if __name__ == "__main__":
    main()


__all__ = ["dispatch_hook", "main"]
