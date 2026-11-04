"""e2e (HATS-2139)

flow:   a supervisor answering a native Kimi approval for plan -> execute
cmds:
    PreToolUse -> PermissionResult -> rack transition DEMO-042 execute
expect: the original command runs once after approval; reject, missing result,
        and replay never reach the isolated rack executable
why:    the composed hook chain and the real command wrapper must share one
        one-shot approval even though Kimi ignores updatedInput
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from _helpers.env import checkout_pythonpath
from _helpers.git import git as _git
from _helpers.sessions import stand_in_wrapped_session
from ai_hats_core.layout import ProjectLayout

pytestmark = [pytest.mark.integration, pytest.mark.consent]

REPO_ROOT = Path(__file__).resolve().parents[2]
COMMAND = "rack transition DEMO-042 execute"
ARGV = ["transition", "DEMO-042", "execute"]
SESSION_ID = "e2e-kimi-native"


def _rack_stub(path: Path, marker: Path) -> None:
    calls = path.parent / "calls.jsonl"
    path.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import sys\n"
        "from pathlib import Path\n"
        f"marker = Path({str(marker)!r})\n"
        f"calls = Path({str(calls)!r})\n"
        "args = sys.argv[1:]\n"
        "if args[:2] == ['context', 'DEMO-042']:\n"
        "    print(json.dumps({'task': {'state': 'plan'}}))\n"
        "    raise SystemExit(0)\n"
        "if args == ['transition', 'DEMO-042', 'execute']:\n"
        "    with calls.open('a') as fh:\n"
        "        fh.write(json.dumps(args) + '\\n')\n"
        "    marker.write_text('DEMO_TRANSITION_EXECUTED\\n')\n"
        "    print('DEMO-042: plan -> execute (simulated)')\n"
        "    raise SystemExit(0)\n"
        "print('unsupported demo rack call: ' + ' '.join(args), file=sys.stderr)\n"
        "raise SystemExit(2)\n",
        encoding="utf-8",
    )
    path.chmod(0o755)


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "proj"
    root.mkdir()
    _git(root, "init", "-b", "master")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "Test")
    (root / "ai-hats.yaml").write_text("task_prefix: SBX\n", encoding="utf-8")
    _git(root, "add", "-A")
    _git(root, "commit", "-m", "init")
    return root


@pytest.fixture
def session(project: Path, tmp_path: Path, checkout_bin: Path):
    marker = tmp_path / "demo-result.txt"
    stub_dir = tmp_path / "demo-bin"
    stub_dir.mkdir()
    _rack_stub(stub_dir / "rack", marker)
    env = os.environ.copy()
    env.pop("AI_HATS_CONSENT_TICKET", None)
    env["PYTHONPATH"] = checkout_pythonpath(REPO_ROOT, env.get("PYTHONPATH", ""))
    env["PATH"] = os.pathsep.join([str(stub_dir), str(checkout_bin), env.get("PATH", "")])
    env["KIMI_CODE_HOME"] = str(tmp_path / "kimi-home")
    env["AI_HATS_ROOT_PID"] = str(os.getpid())
    env["AI_HATS_DIR"] = str(project / ".agent" / "ai-hats")
    env = stand_in_wrapped_session(env, project, SESSION_ID, provider="kimi")
    env["AI_HATS_RUN_MODE"] = "hitl"
    env["AI_HATS_PYTHON"] = sys.executable
    cache = ProjectLayout.at(project).cache.session(SESSION_ID)
    env["AI_HATS_SESSION_CACHE_DIR"] = str(cache)
    return project, env, cache, marker, stub_dir / "calls.jsonl"


def _shim(cache: Path, event: str, payload: dict, env: dict, cwd: Path):
    return subprocess.run(  # noqa: S603 — materialized session hook
        [str(cache / "hooks" / event)],
        input=json.dumps(payload),
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _pre_payload(project: Path) -> dict:
    return {
        "hook_event_name": "PreToolUse",
        "session_id": "kimi-native-session",
        "tool_call_id": "tool-native-1",
        "cwd": str(project),
        "tool_name": "Bash",
        "tool_input": repr({"command": COMMAND}),
    }


def _result_payload(pre: dict, decision: str) -> dict:
    return {
        **pre,
        "hook_event_name": "PermissionResult",
        "tool_input": {"command": COMMAND},
        "decision": decision,
    }


def _run_original(project: Path, env: dict):
    return subprocess.run(  # noqa: S603 — exact command under test
        ["bash", "-c", COMMAND],  # noqa: S607 — resolved through session PATH
        cwd=project,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_approved_native_consent_runs_original_command_once(session) -> None:
    project, env, cache, marker, calls = session
    pre = _pre_payload(project)
    asked = _shim(cache, "PreToolUse", pre, env, project)

    assert asked.returncode == 0, asked.stderr
    spoken = json.loads(asked.stdout)["hookSpecificOutput"]
    assert spoken["permissionDecision"] == "ask"
    assert "updatedInput" not in spoken
    assert not marker.exists()

    answered = _shim(cache, "PermissionResult", _result_payload(pre, "approved"), env, project)
    assert answered.returncode == 0, answered.stderr
    ran = _run_original(project, env)

    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert marker.read_text() == "DEMO_TRANSITION_EXECUTED\n"
    assert len(calls.read_text().splitlines()) == 1

    replayed = _run_original(project, env)

    assert replayed.returncode != 0
    assert "requires supervisor approval" in replayed.stdout + replayed.stderr
    assert len(calls.read_text().splitlines()) == 1


@pytest.mark.parametrize("decision", [None, "rejected"], ids=["no-result", "reject"])
def test_unapproved_native_consent_never_reaches_the_stub(session, decision) -> None:
    project, env, cache, marker, calls = session
    pre = _pre_payload(project)
    asked = _shim(cache, "PreToolUse", pre, env, project)
    assert asked.returncode == 0, asked.stderr
    if decision is not None:
        answered = _shim(cache, "PermissionResult", _result_payload(pre, decision), env, project)
        assert answered.returncode == 0, answered.stderr

    refused = _run_original(project, env)

    assert refused.returncode != 0
    assert "requires supervisor approval" in refused.stdout + refused.stderr
    assert not marker.exists()
    assert not calls.exists()
