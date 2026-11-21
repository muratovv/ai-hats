"""Translate native agy tool events into ai-hats' Claude hook dialect.

The composed runtime-hook library predates provider surfaces and its scripts
consume Claude-shaped ``PreToolUse`` payloads. Keep that compatibility bridge
explicit and surface-local: the dispatcher owns orchestration, while this module
owns every agy-to-Claude tool name and payload conversion — the same division
``ai_hats.surfaces.codex.claude_hook_adapter`` already draws for Codex.

Before this the bridge existed nowhere and half-existed everywhere: the tool
name was translated by one hard-coded branch in the provider, the payload by
four hand-rolled fallbacks inside the hook scripts themselves, and the two
shell guards not at all — so on agy they read an empty command and allowed it.

One direction more than Codex needs: a verdict may REWRITE the tool's input
(the consent ticket), and the rewrite has to leave in the key the
surface spoke in.
"""  # comment-length: allow — which side owns the bridge is the contract

from __future__ import annotations

import os
from pathlib import Path

from ai_hats.env import ENV_SESSION_CACHE_DIR
from ai_hats.paths import AI_HATS_PROJECT_DIR_ENV

from ..hook_channel import matches, native_arg_keys, speak_args
from .profile import PROFILE

_DEFAULT_NATIVE_KEYS = {
    "command": "CommandLine",
    "file_path": "Path",
}
_DECISION_MAP = {
    "allow": "allow",
    "deny": "deny",
    # "ask" honours cached Allow rules such as command(*); "force_ask" always prompts.
    "ask": "force_ask",
    "force_ask": "force_ask",
}


def agy_tool_name(payload: dict) -> str:
    """The tool this call is about, from the PAYLOAD.

    Never from argv: agy may or may not pass the name there, and the dispatcher's
    matcher filter used to switch itself off when it did not — so a Bash guard
    saw file edits and an edit gate saw shell commands. The payload always
    carries it, in one of two spellings.
    """
    if not isinstance(payload, dict):
        return ""
    named = payload.get("tool_name")
    if isinstance(named, str) and named:
        return named
    call = payload.get("toolCall")
    if isinstance(call, dict):
        inner = call.get("name")
        if isinstance(inner, str):
            return inner
    return ""


def matches_claude_hook(matcher: str, agy_tool: str) -> bool:
    """Whether a row's matcher applies to ``agy_tool``.

    A row declares the tool it guards in the matcher vocabulary — that is what
    every skill in the library ships — and the surface is the one that knows its
    own names. Asking the row's author to enumerate them is how exactly one row
    in eight came to name `run_command` while the rest silently guarded nothing.
    """
    return matches(PROFILE, matcher, agy_tool)


def to_claude_payload(payload: dict, event: str = "") -> dict:
    """One agy event as the Claude-shaped payload the hook scripts consume.

    ``event`` is written in because agy may send it on argv or under camelCase
    ``hookEventName``, and a hook reading no ``hook_event_name`` concludes the
    caller does not speak the protocol: ``pre_bash_shared_state_guard.sh``
    answers that with a hard deny instead of the question it would otherwise put.
    """
    if not isinstance(payload, dict):
        return {}
    adapted = dict(payload)
    if not adapted.get("hook_event_name"):
        named_event = event or adapted.get("hookEventName")
        if isinstance(named_event, str) and named_event:
            adapted["hook_event_name"] = named_event
    adapted["tool_input"] = speak_args(PROFILE, _args_of(payload))
    tool = agy_tool_name(payload)
    if tool:
        adapted["tool_name"] = PROFILE.spoken_name(tool)
    if resolved_cwd := _workspace_cwd(payload):
        adapted["cwd"] = resolved_cwd
    return adapted


def _is_under(candidate: str, root: str) -> bool:
    try:
        return Path(candidate).resolve().is_relative_to(Path(root).resolve())
    except (OSError, ValueError):
        return False


def _workspace_cwd(payload: dict) -> str:
    """Restore the real workspace when agy's ``--add-dir`` sort put ``<sc>/rules`` first."""
    cwd = payload.get("cwd")
    cache_dir = os.environ.get(ENV_SESSION_CACHE_DIR, "")
    if not isinstance(cwd, str) or not cwd or not cache_dir or not _is_under(cwd, cache_dir):
        return ""
    workspaces = payload.get("workspacePaths")
    if isinstance(workspaces, list):
        for entry in workspaces:
            if isinstance(entry, str) and entry and not _is_under(entry, cache_dir):
                return entry
    return os.environ.get(AI_HATS_PROJECT_DIR_ENV, "")


def from_claude_decision(decision: dict, payload: dict) -> dict:
    """A hook's Claude-shaped verdict, answered in agy 1.5.13 PreToolHookResult protojson.

    agy 1.5.13 rejects unknown fields on ``PreToolHookResult`` and expects ``{}``
    for ``PostToolUse``; translate Claude's ``hookSpecificOutput`` into top-level
    ``decision`` / ``reason`` / ``overwrite``, mapping ``updatedInput`` keys back
    to the argument names agy expects.
    """
    if not isinstance(decision, dict):
        return decision
    output = decision.get("hookSpecificOutput")
    if not isinstance(output, dict):
        return decision
    if output.get("hookEventName") == "PostToolUse":
        return {}

    result: dict = {}
    perm = output.get("permissionDecision")
    if isinstance(perm, str) and (mapped := _DECISION_MAP.get(perm.lower())):
        result["decision"] = mapped

    reasons: list[str] = []
    perm_reason = output.get("permissionDecisionReason")
    if isinstance(perm_reason, str) and perm_reason:
        reasons.append(perm_reason)
    extra = output.get("additionalContext")
    if isinstance(extra, str) and extra:
        reasons.append(extra)
    if reasons:
        result["reason"] = "\n".join(reasons)

    updated = output.get("updatedInput")
    if isinstance(updated, dict) and updated:
        args = _args_of(payload)
        spoken = _spoken_keys(payload)
        overwrite: dict = {}
        for key, value in updated.items():
            if key in spoken:
                native = spoken[key]
            elif key in args:
                native = key
            else:
                native = _DEFAULT_NATIVE_KEYS.get(key, key)
            overwrite[native] = value
        result["overwrite"] = overwrite

    if "decision" not in result and (reasons or "overwrite" in result):
        result["decision"] = "allow"

    return result


def _spoken_keys(payload: dict) -> dict:
    """Vocabulary key → the key THIS payload used, for the keys it carried."""
    return native_arg_keys(PROFILE, _args_of(payload))


def _args_of(payload: dict) -> dict:
    """The call's arguments, under whichever of the two keys carried them."""
    if not isinstance(payload, dict):
        return {}
    args = payload.get("tool_input")
    if isinstance(args, dict) and args:
        return args
    call = payload.get("toolCall")
    raw = call.get("args") if isinstance(call, dict) else None
    return raw if isinstance(raw, dict) else {}


__all__ = ["agy_tool_name", "from_claude_decision", "matches_claude_hook", "to_claude_payload"]
