"""Run composed ai-hats hooks for native kimi hook events."""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import replace
from pathlib import Path
from typing import Mapping

from ai_hats.env import (
    ENV_AI_HATS_DIR,
    ENV_RUN_MODE,
    ENV_RUN_MODE_HITL,
    ENV_SESSION_CACHE_DIR,
)
from ai_hats_library.hooks import consent_ticket
from ai_hats_observe.trace import ENV_SESSION_ID

from ..hook_dispatch import inside_session_mirror
from ..hook_channel import (
    ChainDecision,
    ChainVerdict,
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
    """The composed rows for ``event``, or a manifest error naming what is wrong."""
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


def _undeliverable(reason: str, event: HookEvent | None = None) -> ChainVerdict:
    return undeliverable(
        f"ai-hats-kimi-hook: {reason}",
        event=event,
        project_dir=project_dir_from(os.environ),
    )


_TICKET_ASSIGNMENT = re.compile(r"(?:\A|\s)AI_HATS_CONSENT_TICKET=([0-9a-f]{32})(?=\s)")


def _prepare_native_ask(raw: ChainVerdict, payload: dict) -> ChainVerdict:
    if (
        os.environ.get(ENV_RUN_MODE) != ENV_RUN_MODE_HITL
        or raw.decision is not ChainDecision.ASK
        or raw.updated_input is None
    ):
        return raw
    command = raw.updated_input.get("command")
    matches = list(_TICKET_ASSIGNMENT.finditer(command)) if isinstance(command, str) else []
    if len(matches) != 1:
        return raw
    adapted = to_claude_hook_calls(payload, "PreToolUse")[0].payload
    call = consent_ticket.NativeCall(
        session_id=str(payload.get("session_id", "")),
        tool_call_id=str(payload.get("tool_call_id", "")),
        cwd=str(payload.get("cwd", "")),
        tool_input=adapted["tool_input"],
    )
    if consent_ticket.prepare_native(matches[0].group(1), call, start=Path(call.cwd)):
        return replace(raw, updated_input=None)
    return replace(
        raw,
        decision=ChainDecision.DENY,
        reason="ai-hats-kimi-hook: consent ticket was not bound to the native approval",
        updated_input=None,
    )


def _speaks():
    if os.environ.get(ENV_RUN_MODE) == ENV_RUN_MODE_HITL:
        return replace(PROFILE.speaks, can_ask=True)
    return PROFILE.speaks


def _reply(raw: ChainVerdict, payload: dict | None = None) -> int:
    """Reduce to what kimi can utter, then say it in its native protocol."""
    if payload is not None:
        raw = _prepare_native_ask(raw, payload)
    verdict = reduce_to(_speaks(), raw)
    relay_stderr(verdict)
    if verdict.decision is ChainDecision.ASK:
        spoken = {
            "hookEventName": "PreToolUse",
            "permissionDecision": "ask",
            "permissionDecisionReason": worded(verdict),
        }
        sys.stdout.write(json.dumps({"hookSpecificOutput": spoken}) + "\n")
        return 0
    if verdict.decision is ChainDecision.DENY:
        sys.stderr.write(worded(verdict) + "\n")
        return 2
    return 0


def _permission_result(*, stdin=None) -> int:
    source = stdin if stdin is not None else sys.stdin
    try:
        payload = json.loads(source.read())
    except (OSError, ValueError) as exc:
        sys.stderr.write(f"ai-hats-kimi-hook: invalid PermissionResult payload: {exc}\n")
        return 0
    if not isinstance(payload, dict):
        sys.stderr.write("ai-hats-kimi-hook: PermissionResult payload is not an object\n")
        return 0
    adapted = to_claude_hook_calls(payload, "PermissionResult")[0].payload
    call = consent_ticket.NativeCall(
        session_id=str(payload.get("session_id", "")),
        tool_call_id=str(payload.get("tool_call_id", "")),
        cwd=str(payload.get("cwd", "")),
        tool_input=adapted["tool_input"],
    )
    decision = str(payload.get("decision", ""))
    if not consent_ticket.record_native_result(call, decision, start=Path(call.cwd)):
        sys.stderr.write("ai-hats-kimi-hook: no pending ticket matched PermissionResult\n")
    return 0


def dispatch_hook(event: str, *, stdin=None) -> int:
    """Run the composed chain for one kimi event; the exit code is the verdict."""
    if event == "PermissionResult":
        return _permission_result(stdin=stdin)
    bound = HookEvent.parse(event)
    if bound is None:
        # Nothing composed can bind here, so there is no gate to have missed.
        sys.stderr.write(f"ai-hats-kimi-hook: unsupported event: {event}\n")
        return 0
    source = stdin if stdin is not None else sys.stdin
    try:
        payload = json.loads(source.read())
    except (OSError, ValueError) as exc:
        return _reply(_undeliverable(f"invalid payload: {exc}", bound))
    if not isinstance(payload, dict):
        return _reply(_undeliverable("payload is not an object", bound))
    for note in payload_drift_notes(payload):
        sys.stderr.write(f"ai-hats-kimi-hook: payload drift: {note}\n")
    try:
        rows = _rows(_load_manifest(os.environ), bound)
    except _ManifestError as exc:
        return _reply(_undeliverable(str(exc), bound))

    return _reply(
        run_chain(
            PROFILE,
            event=bound,
            rows=rows,
            calls=to_claude_hook_calls(payload, event),
            project_dir=project_dir_from(os.environ),
        ),
        payload,
    )


def main() -> None:
    if len(sys.argv) != 2:
        sys.stderr.write("usage: python -m ai_hats.surfaces.kimi.hook_dispatcher EVENT\n")
        raise SystemExit(2)
    raise SystemExit(dispatch_hook(sys.argv[1]))


if __name__ == "__main__":
    main()


__all__ = ["dispatch_hook", "main"]
