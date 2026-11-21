"""e2e (HATS-1776)

flow:   an agent on the agy surface running a shell command past the composed guards
cmds:
    python -m ai_hats.surfaces.agy.hook_dispatcher PreToolUse   # what agy's global hook runs
expect: the whole composed PreToolUse chain fires on agy's own tool and argument
        names, and refuses what it refuses on Claude
why: the chain was only ever driven on the Claude road, so two shipped guards —
     the shared-state backstop among them — were installed on agy and never
     invoked once, and nothing went red
"""

from __future__ import annotations

from ai_hats_core.layout import ProjectLayout

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from _helpers.git import git as _git

pytestmark = [pytest.mark.integration, pytest.mark.guards, pytest.mark.surfaces]

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SESSION_ID = "sid-agy-chain"

#: What the guards are for. Both are refused on the Claude road today; neither
#: was ever asked on this one.
FORCE_PUSH = "git push --force origin master"
DESTRUCTIVE = "rm -rf /"


def _project(tmp_path: Path) -> Path:
    project = tmp_path / "project"
    project.mkdir()
    _git(project, "init", "-b", "master")
    _git(project, "config", "user.email", "t@t.io")
    _git(project, "config", "user.name", "t")
    (project / "code.py").write_text("print('hi')\n")
    _git(project, "add", ".")
    _git(project, "commit", "-m", "init")
    return project


def _session_plan(project: Path, home: Path, *, middleware: bool = False):
    """Compose a role onto agy and build its session, the way launch does.

    ``HOME`` is redirected because the plan registers agy's global dispatcher in
    the home the host was probed with — hermetic here, not a write into whoever
    runs this.
    """
    from _helpers.sessions import build_session
    from tests._plan_helpers import composition_of

    from ai_hats.assembler import Assembler
    from ai_hats.surfaces.agy.provider import AgySurface

    asm = Assembler(REPO_ROOT)
    composition = composition_of(
        asm.composer.compose("maintainer"), layout=ProjectLayout.at(project), resolver=asm.resolver
    )
    return build_session(
        project,
        composition,
        AgySurface(),
        SESSION_ID,
        environ={**os.environ, "HOME": str(home)},
        middleware=middleware,
    )


def _session(project: Path, home: Path) -> Path:
    return _session_plan(project, home).root


def _agy_call(command: str) -> str:
    """agy's own spelling of a terminal call: `toolCall.args.CommandLine`."""
    return json.dumps(
        {
            "hookEventName": "PreToolUse",
            "toolCall": {"name": "run_command", "args": {"CommandLine": command}},
            "cwd": ".",
        }
    )


def _dispatch(
    project: Path,
    cache: Path,
    payload: str,
    *,
    pass_argv_event: bool = True,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("AI_HATS_")}
    if extra_env:
        env.update(extra_env)
    env.update(
        {
            "AI_HATS_SESSION_ID": SESSION_ID,
            "AI_HATS_PROJECT_DIR": str(project),
            "AI_HATS_SESSION_CACHE_DIR": str(cache),
            "AI_HATS_SESSION_IDENTITY": json.dumps(
                {
                    "v": 1,
                    "id": SESSION_ID,
                    "role": "maintainer",
                    "provider": "agy",
                    "project_dir": str(project),
                    "session_dir": str(cache),
                    "session_cache_dir": str(cache),
                    "skills_root": str(cache / "rules" / ".agents" / "skills"),
                }
            ),
        }
    )
    cmd = [sys.executable, "-m", "ai_hats.surfaces.agy.hook_dispatcher"]
    if pass_argv_event:
        cmd.append("PreToolUse")
    return subprocess.run(  # noqa: S603 - our own dispatcher, the way agy runs it
        cmd,
        input=payload,
        cwd=str(project),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def _decisions(said: str) -> list[dict]:
    """Every agy 1.5.13 PreToolHookResult verdict the chain printed, in order."""
    decoder = json.JSONDecoder()
    out: list[dict] = []
    rest = said.strip()
    while rest.startswith("{"):
        try:
            parsed, end = decoder.raw_decode(rest)
        except ValueError:
            break
        if isinstance(parsed, dict) and "decision" in parsed:
            out.append(parsed)
        rest = rest[end:].strip()
    return out


@pytest.fixture
def agy_chain(tmp_path: Path):
    project = _project(tmp_path)
    cache = _session(project, tmp_path / "home")
    return lambda command: _dispatch(project, cache, _agy_call(command))


def test_the_manifest_carries_the_bash_guards_at_all(tmp_path: Path):
    """Before the chain: the rows must BE there. They always were — that is what
    made the miss invisible, since every report showed them installed."""
    cache = _session(_project(tmp_path), tmp_path / "home")

    manifest = json.loads((cache / "hooks.json").read_text())
    commands = [h.get("command", "") for h in manifest.get("PreToolUse", [])]

    assert any("pre_bash_shared_state_guard.sh" in c for c in commands), commands
    assert any("safety_gate.py" in c for c in commands), commands


def test_a_destructive_command_is_refused_on_agys_own_names(agy_chain):
    """The chain, driven end to end on agy's tool and argument spelling."""
    res = agy_chain(DESTRUCTIVE)

    verdicts = _decisions(res.stdout)
    assert any(v.get("decision") == "deny" for v in verdicts), res.stdout or res.stderr
    assert "hookSpecificOutput" not in res.stdout


def test_the_shared_state_backstop_reaches_a_force_push_here_too(agy_chain):
    """The guard `rule_pause_before_shared_state_write` names as its backstop.
    Its matcher says `Bash`; agy calls the tool `run_command`; until the bridge
    the dispatcher compared those two literally and skipped the row."""
    res = agy_chain(FORCE_PUSH)

    verdicts = _decisions(res.stdout)
    gated = [v for v in verdicts if v.get("decision") in {"deny", "force_ask"}]
    assert gated, f"a force-push passed the whole chain: {res.stdout or res.stderr}"
    assert all(v.get("decision") != "ask" for v in verdicts), "bare ask bows to Allow:[command(*)]"
    assert "hookSpecificOutput" not in res.stdout


def test_an_ordinary_command_is_not_gated(agy_chain):
    """The other half of a guard being armed: it must not fire on everything.
    A dispatcher that ran every hook on every call would pass the tests above
    while denying `ls`."""
    res = agy_chain("ls -la")

    denied = [v for v in _decisions(res.stdout) if v.get("decision") == "deny"]
    assert not denied, res.stdout


def test_agy_15_write_file_in_main_checkout_is_denied_via_camelcase_stdin(tmp_path: Path):
    """agy 1.5.13 sends ``hookEventName`` on stdin with no argv and ``write_file``/``Path``."""
    project = _project(tmp_path)
    cache = _session(project, tmp_path / "home")
    payload = json.dumps(
        {
            "hookEventName": "PreToolUse",
            "toolCall": {
                "name": "write_file",
                "args": {"Path": str(project / "code.py"), "Content": "x = 1\n"},
            },
            "cwd": str(project),
        }
    )

    res = _dispatch(project, cache, payload, pass_argv_event=False)

    verdicts = _decisions(res.stdout)
    assert any(v.get("decision") == "deny" for v in verdicts), res.stdout or res.stderr
    assert "hookSpecificOutput" not in res.stdout


def test_consent_gated_command_emits_force_ask_with_ticket_overwrite(tmp_path: Path):
    """Consent moves must emit ``force_ask`` (not ``ask``, which bows to
    ``Allow:[command(*)]``) together with an ``AI_HATS_CONSENT_TICKET=`` overwrite
    under agy's ``CommandLine`` key."""
    from _helpers.sessions import consent_rows

    project = _project(tmp_path)
    plan = _session_plan(project, tmp_path / "home", middleware=True)
    (plan.root / "role_materialization.json").write_text(
        json.dumps(
            {
                "role": "maintainer",
                "checks": [],
                "consent": consent_rows(REPO_ROOT, "maintainer", provider="agy"),
            }
        ),
        encoding="utf-8",
    )
    res = _dispatch(
        project,
        plan.root,
        _agy_call("rack transition HATS-1 done"),
        pass_argv_event=False,
        extra_env={
            k: v for k, v in plan.env.items() if k in {"AI_HATS_CONSENT_WRAPPER_CONFIG", "PATH"}
        },
    )

    assert res.returncode == 0, res.stderr
    verdicts = _decisions(res.stdout)
    assert len(verdicts) == 1, res.stdout
    assert verdicts[0]["decision"] == "force_ask", verdicts[0]
    overwritten = verdicts[0].get("overwrite", {}).get("CommandLine", "")
    assert overwritten.startswith("AI_HATS_CONSENT_TICKET="), verdicts[0]
    assert overwritten.endswith("rack transition HATS-1 done"), verdicts[0]
