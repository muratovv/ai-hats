"""Tests for ai-hats-hook-dispatcher in AGY surface plugin."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ai_hats.surfaces.agy.hook_dispatcher import dispatch_hook
from ai_hats.surfaces.hook_channel import HOOK_TIMEOUT_S, resolve_hook_timeout


def _in_session(monkeypatch, session_id: str, project: Path) -> None:
    """A session as its launcher writes it — the envelope AND its scalars.

    Written out rather than imported from ``SessionIdentity``: the dispatcher
    reads the wire, so its tests describe the wire (ADR-0025 D1).
    """
    monkeypatch.setenv(
        "AI_HATS_SESSION_IDENTITY",
        json.dumps(
            {
                "v": 1,
                "id": session_id,
                "role": "maintainer",
                "provider": "agy",
                "project_dir": str(project),
                "session_dir": str(project / "session"),
                "skills_root": "",
            }
        ),
    )
    monkeypatch.setenv("AI_HATS_SESSION_ID", session_id)
    monkeypatch.setenv("AI_HATS_PROJECT_DIR", str(project))


def test_dispatcher_noop_when_session_id_missing(monkeypatch) -> None:
    monkeypatch.delenv("AI_HATS_SESSION_IDENTITY", raising=False)
    monkeypatch.delenv("AI_HATS_SESSION_ID", raising=False)
    monkeypatch.delenv("AI_HATS_PROJECT_DIR", raising=False)

    res = dispatch_hook("PreToolUse")
    assert res == 0


def _said(capsys) -> dict:
    """The verdict agy acts on, off stdout."""
    out = capsys.readouterr().out.strip()
    return json.loads(out) if out else {}


def test_a_reclaimed_cache_dir_refuses_rather_than_passing_the_call(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """Pin set + no manifest is a reclaimed cache dir, not a hook-less session.

    The earlier choice was to report and keep going here; an incident is what that cost —
    a live session ran with every gate off and one stderr line to show for it.
    The choice is reversed: this refuses like every other surface, and
    ``AI_HATS_GATE_BROKEN_ACK`` is the way past that a human can actually use.
    """
    project = tmp_path / "project"
    project.mkdir()
    cache_dir = tmp_path / "cache"

    _in_session(monkeypatch, "sid-test", project)
    monkeypatch.setenv("AI_HATS_SESSION_CACHE_DIR", str(cache_dir))
    monkeypatch.delenv("AI_HATS_GATE_BROKEN_ACK", raising=False)

    assert dispatch_hook("PreToolUse") == 0
    spoken = _said(capsys)
    assert spoken["decision"] == "deny"
    assert "no hooks manifest at" in spoken["reason"]
    assert "AI_HATS_GATE_BROKEN_ACK" in spoken["reason"]


def test_the_hatch_lets_a_human_past_the_reclaimed_dir(tmp_path: Path, monkeypatch, capsys) -> None:
    """The refusal above is only defensible because this one passes."""
    project = tmp_path / "project"
    project.mkdir()
    _in_session(monkeypatch, "sid-hatch", project)
    monkeypatch.setenv("AI_HATS_SESSION_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("AI_HATS_GATE_BROKEN_ACK", "1")

    assert dispatch_hook("PreToolUse") == 0
    assert _said(capsys) == {}, "an opened hatch must not still emit a refusal"


def _seed_manifest(cache_dir: Path, hook_script: Path) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "PreToolUse": [{"matcher": "Edit", "command": str(hook_script), "tag": "test:hook"}]
    }
    (cache_dir / "hooks.json").write_text(json.dumps(manifest))


def _marker_hook(tmp_path: Path) -> tuple[Path, Path]:
    marker_file = tmp_path / "hook_ran.txt"
    hook_script = tmp_path / "test_hook.sh"
    hook_script.write_text(f"#!/bin/sh\necho 'OK' > '{marker_file}'\n")
    hook_script.chmod(0o755)
    return marker_file, hook_script


def test_dispatcher_executes_hook_from_pinned_cache_dir(tmp_path: Path, monkeypatch) -> None:
    """The pin is the channel — the manifest lives wherever it points."""
    project = tmp_path / "project"
    project.mkdir()
    cache_dir = tmp_path / "out-of-tree" / "sessions" / "sid-exec"
    marker_file, hook_script = _marker_hook(tmp_path)
    _seed_manifest(cache_dir, hook_script)

    _in_session(monkeypatch, "sid-exec", project)
    monkeypatch.setenv("AI_HATS_SESSION_CACHE_DIR", str(cache_dir))

    res = dispatch_hook("PreToolUse", tool_name="Edit")
    assert res == 0
    assert marker_file.read_text().strip() == "OK"


def test_a_gone_session_manifest_holds_the_users_hooks_back_too(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """They gate a call that is not going to happen.

    The reverse of what this asserted while the dispatcher passed the call
    through: running the user's PreToolUse hooks behind a refusal would fire
    their side effects for a tool call ai-hats has just cancelled.
    """
    home = tmp_path / "home"
    (home / ".gemini" / "config").mkdir(parents=True)
    marker_file, hook_script = _marker_hook(tmp_path)
    (home / ".gemini" / "config" / "hooks.json").write_text(
        json.dumps({"PreToolUse": [{"matcher": "*", "command": str(hook_script)}]})
    )

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("AI_HATS_GATE_BROKEN_ACK", raising=False)
    _in_session(monkeypatch, "sid-gone", tmp_path / "project")
    monkeypatch.setenv("AI_HATS_SESSION_CACHE_DIR", str(tmp_path / "reclaimed"))

    assert dispatch_hook("PreToolUse", tool_name="Edit") == 0
    assert _said(capsys)["decision"] == "deny"
    assert not marker_file.exists(), "a user hook ran for a call that was refused"


def test_dispatcher_without_the_pin_refuses_instead_of_exiting_quietly(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """An ai-hats session with no pin has unreachable hooks (a known failure class).

    Passing quietly is what "this session has no hooks" looks like, so it hid
    unreachable guards rather than reporting them.
    """
    _in_session(monkeypatch, "sid-stale", tmp_path / "project")
    monkeypatch.delenv("AI_HATS_SESSION_CACHE_DIR", raising=False)
    monkeypatch.delenv("AI_HATS_GATE_BROKEN_ACK", raising=False)

    assert dispatch_hook("PreToolUse", tool_name="Edit") == 0
    spoken = _said(capsys)
    assert spoken["decision"] == "deny"
    assert "AI_HATS_SESSION_CACHE_DIR unset" in spoken["reason"]


@pytest.mark.parametrize("raw", ["", "   ", "abc", "0", "-5", "nonsense60"])
def test_unusable_budget_override_keeps_the_default(monkeypatch, raw: str) -> None:
    """A typo in the override must not disarm the bound.

    Every value here is one an operator could plausibly export; if any of them
    resolved to 0 or a negative, the hook would run unbounded again — the exact
    defect the budget exists to close, reintroduced through a config channel.
    """
    monkeypatch.setenv("AI_HATS_AGY_HOOK_TIMEOUT_S", raw)

    assert resolve_hook_timeout() == HOOK_TIMEOUT_S


def test_positive_budget_override_is_honoured(monkeypatch) -> None:
    monkeypatch.setenv("AI_HATS_AGY_HOOK_TIMEOUT_S", "2.5")

    assert resolve_hook_timeout() == 2.5


# --- the claude bridge, driven through the dispatcher -----------


def _agy_payload(tool: str = "run_command", command: str = "git push --force") -> str:
    return json.dumps(
        {
            "hook_event_name": "PreToolUse",
            "toolCall": {"name": tool, "args": {"CommandLine": command}},
        }
    )


def _recording_hook(tmp_path: Path, *, answers: str = "") -> tuple[Path, Path]:
    """A hook that writes down the payload it was handed, and optionally answers."""
    seen = tmp_path / "seen.json"
    script = tmp_path / "record_hook.sh"
    body = f"#!/bin/sh\ncat > '{seen}'\n"
    if answers:
        body += f"cat <<'HOOK_ANSWER'\n{answers}\nHOOK_ANSWER\n"
    script.write_text(body)
    script.chmod(0o755)
    return seen, script


def _manifest(cache_dir: Path, script: Path, matcher: str) -> None:
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "hooks.json").write_text(
        json.dumps({"PreToolUse": [{"matcher": matcher, "command": str(script), "tag": "t"}]})
    )


def _session(tmp_path: Path, monkeypatch, sid: str) -> Path:
    project = tmp_path / "project"
    project.mkdir(exist_ok=True)
    cache_dir = tmp_path / "cache" / sid
    _in_session(monkeypatch, sid, project)
    monkeypatch.setenv("AI_HATS_SESSION_CACHE_DIR", str(cache_dir))
    monkeypatch.delenv("AGY_TOOL_NAME", raising=False)
    return cache_dir


def test_a_bash_row_fires_on_agys_terminal_tool(tmp_path: Path, monkeypatch) -> None:
    """The measured hole: every shipped `Bash` row was compared literally against
    `run_command`, so the shared-state guard never ran on this surface once."""
    cache_dir = _session(tmp_path, monkeypatch, "sid-bash")
    seen, script = _recording_hook(tmp_path)
    _manifest(cache_dir, script, "Bash")
    payload = _agy_payload()

    # Named the way the surface names it — the comparison that used to be literal.
    assert dispatch_hook("PreToolUse", tool_name="run_command", stdin_data=payload) == 0
    assert seen.is_file(), "the guard was installed and never invoked"


def test_the_hook_is_handed_the_claude_dialect(tmp_path: Path, monkeypatch) -> None:
    """Translated once, here — not by four hand-rolled fallbacks and two scripts
    that never learned to."""
    cache_dir = _session(tmp_path, monkeypatch, "sid-dialect")
    seen, script = _recording_hook(tmp_path)
    _manifest(cache_dir, script, "Bash")
    dispatch_hook("PreToolUse", stdin_data=_agy_payload(command="rm -rf /"))

    handed = json.loads(seen.read_text())
    assert handed["tool_input"]["command"] == "rm -rf /"
    assert handed["tool_name"] == "Bash"


def test_the_tool_name_is_taken_from_the_payload_when_argv_is_silent(
    tmp_path: Path, monkeypatch
) -> None:
    """A row for another class must NOT fire. Before this the filter read the
    name from argv alone, and a silent argv switched matching off entirely —
    every hook then ran on every call, edit gates on shell commands included."""
    cache_dir = _session(tmp_path, monkeypatch, "sid-argv")
    seen, script = _recording_hook(tmp_path)
    _manifest(cache_dir, script, "Edit|Write|MultiEdit")
    dispatch_hook("PreToolUse", stdin_data=_agy_payload())

    assert not seen.exists(), "an edit-tool row fired on a terminal call"


def test_a_rewritten_input_leaves_in_the_key_agy_speaks(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """The consent ticket. Answered under `command`, agy finds no
    rewrite and runs the original line — a gate that asks and is then ignored."""
    cache_dir = _session(tmp_path, monkeypatch, "sid-ticket")
    ticket = "AI_HATS_CONSENT" + "_TICKET=t git push --force"
    answer = json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "ask",
                "updatedInput": {"command": ticket},
            }
        }
    )
    _seen, script = _recording_hook(tmp_path, answers=answer)
    _manifest(cache_dir, script, "Bash")
    assert dispatch_hook("PreToolUse", stdin_data=_agy_payload()) == 0

    said = json.loads(capsys.readouterr().out)
    assert said["decision"] == "force_ask"
    assert said["overwrite"] == {"CommandLine": ticket}
    assert "hookSpecificOutput" not in said


class TestArrivalsNothingComposedCanBindTo:
    """Only PreToolUse and PostToolUse are bindable; unbindable arrivals stay no-ops."""

    @pytest.mark.parametrize("arrival", ["Stop", "Notification", "PostInvocation"])
    def test_the_composed_chain_stays_out_of_it(
        self, tmp_path: Path, monkeypatch, arrival: str
    ) -> None:
        cache_dir = _session(tmp_path, monkeypatch, f"sid-{arrival.lower()}")
        seen, script = _recording_hook(tmp_path)
        _manifest(cache_dir, script, "Bash")

        assert dispatch_hook(arrival, stdin_data=_agy_payload()) == 0
        assert not seen.exists(), f"{arrival} ran the whole PreToolUse gate chain"

    @pytest.mark.parametrize("arrival", ["Stop", "Notification", "PostInvocation"])
    def test_user_hooks_file_is_not_re_executed_on_unbindable_arrivals(
        self, tmp_path: Path, monkeypatch, arrival: str
    ) -> None:
        """agy 1.5.13 loads ~/.gemini/config/hooks.json natively; re-running it here
        would fire every user hook twice."""
        home = tmp_path / "home"
        (home / ".gemini" / "config").mkdir(parents=True)
        user_marker = tmp_path / "user_ran.txt"
        user_script = tmp_path / "user_hook.sh"
        user_script.write_text(f"#!/bin/sh\necho 'USER' > '{user_marker}'\n")
        user_script.chmod(0o755)
        (home / ".gemini" / "config" / "hooks.json").write_text(
            json.dumps({arrival: [{"matcher": "*", "command": str(user_script)}]})
        )
        monkeypatch.setenv("HOME", str(home))
        cache_dir = _session(tmp_path, monkeypatch, f"sid-user-{arrival.lower()}")
        seen, script = _recording_hook(tmp_path)
        _manifest(cache_dir, script, "Bash")

        assert dispatch_hook(arrival, stdin_data=_agy_payload()) == 0
        assert not user_marker.exists(), "dispatcher re-ran ~/.gemini/config/hooks.json"
        assert not seen.exists(), "the composed chain ran on an unbindable arrival"


def test_the_hook_is_told_which_event_it_is_answering(tmp_path: Path, monkeypatch) -> None:
    """cline, codex and the opencode plugin all set it; agy alone did not.

    `pre_bash_shared_state_guard.sh` reads `hook_event_name`, and its absence is
    how that script decides the caller does not speak the protocol — so it took
    the `deny_hard` branch instead of `emit_ask`, giving a hard block with no
    consent path on a surface whose profile declares it can ask with a ticket.
    """
    cache_dir = _session(tmp_path, monkeypatch, "sid-event")
    seen, script = _recording_hook(tmp_path)
    _manifest(cache_dir, script, "Bash")
    # The event on argv and NOWHERE in the payload — which is how agy sends it,
    # and why a fixture that spells hook_event_name itself proves nothing.
    native = json.dumps({"toolCall": {"name": "run_command", "args": {"CommandLine": "git push"}}})
    dispatch_hook("PreToolUse", stdin_data=native)

    assert json.loads(seen.read_text())["hook_event_name"] == "PreToolUse"


def test_camelcase_hook_event_name_dispatches_without_argv(tmp_path: Path, monkeypatch) -> None:
    """agy 1.5.13 passes ``hookEventName`` on stdin and nothing on argv."""
    cache_dir = _session(tmp_path, monkeypatch, "sid-camel")
    seen, script = _recording_hook(tmp_path)
    _manifest(cache_dir, script, "Edit|Write|MultiEdit")
    native = json.dumps(
        {
            "hookEventName": "PreToolUse",
            "toolCall": {"name": "write_file", "args": {"Path": "/repo/a.py", "Content": "hi"}},
        }
    )

    assert dispatch_hook(None, stdin_data=native) == 0
    handed = json.loads(seen.read_text())
    assert handed["hook_event_name"] == "PreToolUse"
    assert handed["tool_name"] == "Edit"
    assert handed["tool_input"]["file_path"] == "/repo/a.py"


def test_post_tool_use_allow_with_nudge_emits_no_pretool_fields(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """agy 1.5.13 PostToolHookResult rejects unknown fields; ALLOW stays quiet."""
    cache_dir = _session(tmp_path, monkeypatch, "sid-post")
    nudge = json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "PostToolUse",
                "additionalContext": "lint advisory",
            }
        }
    )
    _seen, script = _recording_hook(tmp_path, answers=nudge)
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "hooks.json").write_text(
        json.dumps({"PostToolUse": [{"matcher": "Edit|Write|MultiEdit", "command": str(script)}]})
    )
    native = json.dumps(
        {
            "hookEventName": "PostToolUse",
            "toolCall": {"name": "edit_file", "args": {"Path": "/repo/a.py"}},
        }
    )

    assert dispatch_hook(None, stdin_data=native) == 0
    assert _said(capsys) == {}


def test_profile_dialect_matches_measured_agy_15_capabilities() -> None:
    from ai_hats.surfaces.agy.profile import PROFILE

    assert PROFILE.speaks.can_ask is True
    assert PROFILE.speaks.can_ask_with_ticket is True
    assert PROFILE.speaks.can_deny_after is False
    assert PROFILE.speaks.can_carry_nudges is False
    assert PROFILE.imposed_status == 0
    assert PROFILE.forwards_hook_status is False


def test_pretool_allow_with_nudge_is_dropped_by_dialect(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """agy 1.5.13 PreToolUse allow does not forward reason to the model; dialect drops nudges."""
    cache_dir = _session(tmp_path, monkeypatch, "sid-pre-nudge")
    nudge = json.dumps(
        {
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "additionalContext": "prefer Read over cat",
            }
        }
    )
    _seen, script = _recording_hook(tmp_path, answers=nudge)
    _manifest(cache_dir, script, "Bash")

    assert dispatch_hook(None, stdin_data=_agy_payload()) == 0
    assert _said(capsys) == {}


def test_post_tool_use_deny_emits_empty_protojson_and_relays_stderr(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    """PostToolHookResult rejects decision fields; emit {} and log refusal on stderr."""
    cache_dir = _session(tmp_path, monkeypatch, "sid-post-deny")
    refusal = json.dumps({"decision": "block", "reason": "post check failed"})
    _seen, script = _recording_hook(tmp_path, answers=refusal)
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "hooks.json").write_text(
        json.dumps({"PostToolUse": [{"matcher": "Edit|Write|MultiEdit", "command": str(script)}]})
    )
    native = json.dumps(
        {
            "hookEventName": "PostToolUse",
            "toolCall": {"name": "edit_file", "args": {"Path": "/repo/a.py"}},
        }
    )

    assert dispatch_hook(None, stdin_data=native) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out) == {}
    assert "post check failed" in captured.err


def test_dispatcher_does_not_re_execute_native_user_hooks_json(tmp_path: Path, monkeypatch) -> None:
    """agy 1.5.13 loads ~/.gemini/config/hooks.json natively alongside .agents/hooks.json;
    re-running it from the dispatcher would double-fire every user hook."""
    home = tmp_path / "home"
    (home / ".gemini" / "config").mkdir(parents=True)
    ledger = tmp_path / "user_ledger.txt"
    pre_hook = tmp_path / "pre.sh"
    pre_hook.write_text(f"#!/bin/sh\necho pre >> '{ledger}'\n")
    pre_hook.chmod(0o755)
    (home / ".gemini" / "config" / "hooks.json").write_text(
        json.dumps(
            {
                "custom": {
                    "enabled": True,
                    "PreToolUse": [
                        {
                            "matcher": "run_command",
                            "hooks": [{"type": "command", "command": str(pre_hook)}],
                        }
                    ],
                }
            }
        )
    )
    monkeypatch.setenv("HOME", str(home))
    cache_dir = _session(tmp_path, monkeypatch, "sid-no-double-user")
    cache_dir.mkdir(parents=True, exist_ok=True)
    (cache_dir / "hooks.json").write_text(json.dumps({}))

    assert (
        dispatch_hook(
            None,
            stdin_data=json.dumps(
                {
                    "hookEventName": "PreToolUse",
                    "toolCall": {"name": "run_command", "args": {"CommandLine": "ls"}},
                }
            ),
        )
        == 0
    )
    assert not ledger.exists()
