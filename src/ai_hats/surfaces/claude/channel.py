"""claude's four answers on the shared hook channel.

Everything between reading stdin and writing the reply is
:func:`ai_hats.surfaces.hook_dispatch.dispatch`; this package holds only what
claude alone can answer. A test refuses a call to the chain's primitives from
here, so reaching past `dispatch` cannot happen quietly.

Why claude runs its gates through ai-hats when the harness already runs them:
the harness runs them fail-open by contract. A gate whose script has vanished
lets the call through with `rc=0` and zero bytes on stderr, and one killed by
its own timeout does the same (measured, `poc-hook-delivery.md` M4 and M7).
Neither is reachable from `settings.json`, so owning the execution is the only
way an undelivered gate becomes a refusal.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Mapping, Sequence

from ai_hats.env import ENV_QUESTIONS_ON_WIRE, ENV_SESSION_CACHE_DIR
from ai_hats_observe.trace import ENV_SESSION_ID

from ..hook_channel import (
    ChainDecision,
    ChainVerdict,
    HookCall,
    HookEvent,
    HookRow,
    worded,
)
from ..hook_dispatch import Arrival, ManifestUnresolved, dispatch, manifest_rows
from .profile import PROFILE
from .statusline import is_render, record_quota

if TYPE_CHECKING:
    from ai_hats_observe.canonical import Event


#: The tag that marks a settings entry as ours, per event.
DISPATCHER_TAG = "ai-hats:claude-dispatcher"

#: claude's own name for the arrival that shows the person a prompt.
HOOK_NOTIFICATION = "Notification"

#: The notification the dispatcher observes; the matcher a settings entry binds.
OBSERVED_NOTIFICATION = "permission_prompt"

#: What ``PersonAsked.source`` says when claude's own hook spoke.
OBSERVED_SOURCE = "claude/hooks"

#: What an entry runs when there is no resident dispatcher to ask. Starting one
#: is not optional: an entry that cannot must REFUSE (exit 2) and name the hatch
#: — python honours the hatch everywhere else, and this branch never reaches it.
_SPAWN_ONE = (
    'if [ -n "$AI_HATS_SESSION_ID" ] '
    '&& [ -n "$AI_HATS_SESSION_CACHE_DIR" ] && [ -x "$AI_HATS_PYTHON" ]; '
    'then printf "%s" "$p" | "$AI_HATS_PYTHON" -m ai_hats.surfaces.claude.channel; '
)
_SPAWN = (
    _SPAWN_ONE + 'elif [ -n "$AI_HATS_GATE_BROKEN_ACK" ]; '
    'then printf "%s\\n" "ai-hats-claude-hook: AI_HATS_GATE_BROKEN_ACK set, '
    'SKIPPED: incomplete dispatcher environment" >&2; '
    'else printf "%s\\n" "ai-hats-claude-hook: incomplete dispatcher environment '
    '- set AI_HATS_GATE_BROKEN_ACK=1 to run past it" >&2; '
    "exit 2; fi"
)

#: Ask the session's resident dispatcher, and spawn one only if that fails. The
#: reply is a status line, the verdict as its single line, then stderr to the
#: end. Every way the fast path can fail — no socket, no `nc`, a socket left by
#: a dead session — falls through to `_SPAWN`, which is the same dispatcher
#: doing the same work, so correctness never rides on the fast path being there.
_ASK = (
    'p=$(cat); s="$AI_HATS_HOOK_SOCK"; '
    'if [ -n "$s" ] && [ -S "$s" ]; then '
    'r=$(printf "%s\\n" "$p" | nc -w 5 -U "$s" 2>/dev/null); '
    'if [ -n "$r" ]; then printf "%s\\n" "$r" | { IFS= read -r st; IFS= read -r out; '
    'case "$st" in ""|*[!0-9]*) st=2;; esac; '
    '[ -n "$out" ] && printf "%s\\n" "$out"; cat >&2; exit "$st"; }; '
    "exit $?; fi; fi; "
)

DISPATCHER_COMMAND = "sh -c '" + _ASK + _SPAWN + "'"

#: What `statusLine` runs in a HITL session's settings: the same dispatcher (a
#: render is observed like a notification; no hatch advice, a bar is not a
#: gate), then the person's own command under `sh`, as claude runs it (2.1.273).
STATUSLINE_COMMAND = (
    "sh -c '"
    'p=$(cat); printf "%s" "$p" | ( ' + _ASK + _SPAWN_ONE + "fi ) >/dev/null; "
    'if [ -n "$AI_HATS_STATUSLINE_INNER" ]; then '
    'printf "%s" "$p" | sh -c "$AI_HATS_STATUSLINE_INNER"; fi; '
    "exit 0'"
)


def _a_wait_is_recorded(environ: Mapping[str, str]) -> bool:
    """Whether the session's log already holds an open question with its call.

    Asked only in a headless session, where every question is recorded with its
    call and gets its result on the wire; a terminal session's log can lack a
    result for good, and an open wait read there would silence every prompt after it."""
    from ai_hats_observe.artifacts import EVENT_LOG_JSONL
    from ai_hats_observe.canonical import PersonAsked, ToolResultReceived
    from ai_hats_observe.event_log import read_events

    from ...session_identity import SessionIdentity

    try:
        identity = SessionIdentity.from_env(dict(environ))
        if identity is None:
            return False
        asked: set[str] = set()
        answered: set[str] = set()
        for event in read_events(identity.session_dir / EVENT_LOG_JSONL):
            if isinstance(event, PersonAsked) and event.call_id:
                asked.add(event.call_id)
            elif isinstance(event, ToolResultReceived):
                answered.add(event.call_id)
    except Exception as exc:  # a prompt is still worth recording when the log cannot be read
        print(
            f"ai-hats-hook: open questions not read: {type(exc).__name__}: {exc}", file=sys.stderr
        )
        return False
    return bool(asked - answered)


class ClaudeChannel:
    """The five things only claude can answer."""

    profile = PROFILE

    def arrival(self, payload: dict, argv: Sequence[str]) -> Arrival:
        """From the payload alone: the harness names the event in it, and passes
        no argv the dispatcher could read it from."""
        return Arrival.of(str(payload.get("hook_event_name", "")))

    def rows(self, environ: Mapping[str, str], event: HookEvent) -> list[HookRow]:
        session_id = environ.get(ENV_SESSION_ID, "")
        cache_dir = environ.get(ENV_SESSION_CACHE_DIR, "")
        if not session_id or not cache_dir:
            raise ManifestUnresolved(
                f"incomplete hook identity: {ENV_SESSION_ID} and {ENV_SESSION_CACHE_DIR} "
                f"are required — this session predates the dispatcher; restart it"
            )
        cache = Path(cache_dir)
        skills_root = PROFILE.skills_root(cache)
        if skills_root is None:
            raise ManifestUnresolved(f"{PROFILE.label} declares no session skills mirror")
        return manifest_rows(
            PROFILE.manifest_path(cache),
            event=event,
            session_id=session_id,
            skills_root=skills_root.expanduser().resolve(),
            hooks_root=(cache / "hooks").resolve(),
        )

    def read(self, payload: dict, arrival: Arrival) -> list[HookCall]:
        """One call, untranslated: the payload is already in the vocabulary the
        hooks are written against."""
        return [HookCall(payload, str(payload.get("tool_name", "")))]

    def observe(
        self, payload: dict, arrival: Arrival, environ: Mapping[str, str]
    ) -> "Event | None":
        """Two things only a process claude spawns can see: the person being
        shown claude's own permission prompt, and a status-line render.

        ``Notification`` with ``notification_type: permission_prompt``, measured
        on 2.1.272: it names neither the tool nor the call (the documented
        ``notification_details`` is absent), so the wait carries only the
        surface's message; the open call right before it in the record is the
        one being asked about. A render names no event at all and carries
        ``rate_limits`` — the quota state a PTY session sees nowhere else.
        """  # comment-length: allow — what the measured payloads do and do not carry
        if is_render(payload):
            # A render records its own notices: the memo must follow the record.
            record_quota(payload, environ)
            return None
        if (
            arrival.native != HOOK_NOTIFICATION
            or payload.get("notification_type") != OBSERVED_NOTIFICATION
        ):
            return None
        if environ.get(ENV_QUESTIONS_ON_WIRE) == "1" and _a_wait_is_recorded(environ):
            return None  # one fact, one producer: the question is in the log with its call
        from ai_hats_observe.canonical import AgentId, AskKind, PersonAsked, now

        message = payload.get("message")
        agent = payload.get("agent_id")
        return PersonAsked(
            kind=AskKind.PERMISSION,
            detail=message if isinstance(message, str) and message else None,
            source=OBSERVED_SOURCE,
            ts=now(),
            agent=AgentId(agent) if isinstance(agent, str) and agent else None,
        )

    def emit(self, verdict: ChainVerdict, arrival: Arrival) -> None:
        """Write the dialect `parse_reply` already reads.

        The document carries the refusal, not the status: exit 2 blocks too, but
        its reason travels on stderr alone, which drops the ticket and the
        advice this dialect can hold. `imposed_status` stays 0 for that reason.
        """
        if verdict.decision is ChainDecision.DENY and arrival.event is HookEvent.POST_TOOL_USE:
            # PostToolUse has no `permissionDecision`; this pair is how a refusal
            # is spelled for a call that already ran.
            _write({"decision": "block", "reason": worded(verdict)})
            _also_on_stderr(verdict)
            return
        spoken: dict[str, object] = {"hookEventName": arrival.native}
        if verdict.decision is not ChainDecision.ALLOW:
            spoken["permissionDecision"] = verdict.decision.value
            spoken["permissionDecisionReason"] = worded(verdict)
        if verdict.updated_input is not None:
            spoken["updatedInput"] = verdict.updated_input
        # Carried on every path: the dialect says this surface holds advice, and
        # dropping it on a refusal would make that false for the gates that ran
        # before the objector.
        if verdict.nudges:
            spoken["additionalContext"] = "\n".join(n.text for n in verdict.nudges)
        if len(spoken) > 1:
            _write({"hookSpecificOutput": spoken})
        _also_on_stderr(verdict)


def _write(document: dict) -> None:
    sys.stdout.write(json.dumps(document) + "\n")


def _also_on_stderr(verdict: ChainVerdict) -> None:
    """The model reads the JSON; an operator reading the session log reads this.

    Only a refusal: an allow has nothing a human needs to be told twice.
    """
    if verdict.decision is ChainDecision.DENY:
        sys.stderr.write(worded(verdict) + "\n")


def main() -> None:
    raise SystemExit(dispatch(ClaudeChannel()))


if __name__ == "__main__":
    main()


__all__ = ["DISPATCHER_COMMAND", "STATUSLINE_COMMAND", "ClaudeChannel", "main"]
