"""HATS-1253 — drive the MATERIALIZED PreToolUse chain, not a single hook.

Single-hook tests cannot observe hook B overriding hook A's verdict, which is
how a green test coexisted with the opposite live behaviour. This resolves the
Bash chain from the project's settings.json and returns the composite verdict.
"""

from __future__ import annotations


import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

CLAUDE_PROJECT_DIR_VAR = "$CLAUDE_PROJECT_DIR/"

#: Flags that grant consent. A deny whose text names none of these leaves the
#: agent nowhere to go — see the deny-names-its-hatch invariant (HATS-1253 P4).
ACK_FLAG_RE = re.compile(r"AI_HATS_[A-Z0-9_]*ACK")

#: Keys a surface can spell the Bash command line under. ``safety_gate.py``
#: answers in the key the surface spoke in — Claude Code says ``command``, agy
#: says ``CommandLine`` — so a runner that knows only one drops half the reply.
COMMAND_KEYS = ("command", "CommandLine")


@dataclass(frozen=True)
class Verdict:
    """Composite outcome of the whole chain."""

    decision: str  # "allow" | "deny" | "ask"
    reason: str = ""
    hook: str = ""  # basename of the deciding hook; "" when allowed
    #: Non-gating ``additionalContext`` the chain fed back, joined across hooks.
    #: A nudge never touches ``decision``, so a test reading only the verdict
    #: cannot see what the agent was actually told (HATS-1630).
    context: str = ""
    #: The tool input a hook rewrote, when it did — an `ask` carrying a consent
    #: ticket says both things in ONE reply, and dropping half of it here would
    #: report the question without its payload (HATS-1642).
    updated_input: dict | None = None

    @property
    def denied(self) -> bool:
        return self.decision == "deny"

    @property
    def gated(self) -> bool:
        """The agent may not proceed on its own — the chain said deny or ask.

        Kept distinct from :attr:`denied` (HATS-1308): ``deny`` ends the call,
        ``ask`` hands the decision to the user. Asserting ``denied`` on an
        ``ask`` would misreport the guard just as badly as reading it as allow.
        """
        return self.decision in {"deny", "ask"}

    @property
    def names_ack_flag(self) -> bool:
        return bool(ACK_FLAG_RE.search(self.reason))

    def __str__(self) -> str:  # pragma: no cover - assertion messages only
        if not self.gated:
            return "allow"
        return f"{self.decision} by {self.hook}: {self.reason.strip()[:200]}"


@dataclass(frozen=True)
class Approved:
    """What a real shell did with the command the supervisor approved.

    Deliberately dumb: no verdict verbs, no assertions of its own. The caller
    reads :attr:`returncode` — a helper that swallowed a non-zero exit would
    reproduce the blind spot it exists to remove (HATS-1682 T2).
    """

    command: str
    returncode: int
    stdout: str = ""
    stderr: str = ""

    @property
    def output(self) -> str:
        return self.stdout + self.stderr

    def __str__(self) -> str:  # pragma: no cover - assertion messages only
        return f"exit {self.returncode} from `{self.command}`\n{self.output.strip()[:800]}"


def approved_command(verdict: Verdict) -> str:
    """The command line ``verdict`` approved, in whichever key it answered.

    Raises on anything that is not an `ask` carrying a rewrite: running the
    ORIGINAL command there would silently test the ungated spelling, which is
    the failure mode this whole helper exists to end.
    """
    if verdict.decision != "ask":
        raise AssertionError(
            f"run_approved needs an `ask` to execute; the chain said {verdict}. "
            "Nothing was approved, so there is no approved command to run."
        )
    if not verdict.updated_input:
        raise AssertionError(
            f"the ask carried no updatedInput, so no command was approved: {verdict}"
        )
    for key in COMMAND_KEYS:
        value = verdict.updated_input.get(key)
        if isinstance(value, str) and value.strip():
            return value
    raise AssertionError(
        f"updatedInput names none of {COMMAND_KEYS}: {sorted(verdict.updated_input)}"
    )


def run_approved(
    project: Path,
    verdict: Verdict,
    *,
    env: dict | None = None,
    ack: str | None = None,
    timeout: int = 180,
) -> Approved:
    """Execute the command the chain approved, verbatim, through a real shell.

    Deliberate long contract — noqa: comment-length.

    The rewrite IS the delivery mechanism, so lifting the nonce out and handing
    it to a subprocess as an env var tests a path the product never takes — and
    reported a rewrite that exits 127 as a pass (HATS-1682 T2).

    ``bash -c``, not ``bash -lc``: the harness runs a Bash tool call in a
    non-login shell, and ``-l`` would source the developer's profile — PATH
    edits, exported ack flags — re-injecting the ambient state the harness does
    not have. :func:`_run_one` already runs the hooks that way, so the question
    and its answer meet the same shell.

    Ack hygiene matches :func:`run_tool_chain`: every ``AI_HATS_*ACK`` is
    stripped unless named in ``ack``, because an `ask` is only reachable when
    none was set. ``PATH`` leads with the interpreter's ``bin`` — a bare ``rack``
    would otherwise resolve to whatever checkout the developer's PATH names.
    """
    command = approved_command(verdict)

    base_env = dict(env) if env is not None else os.environ.copy()
    for key in [k for k in base_env if ACK_FLAG_RE.fullmatch(k)]:
        del base_env[key]
    base_env.pop("AI_HATS_YOLO", None)
    if ack:
        base_env[ack] = "1"
    if "AI_HATS_CONSENT_WRAPPER_CONFIG" not in base_env:
        bin_dir = str(Path(sys.executable).parent)
        base_env["PATH"] = os.pathsep.join([bin_dir, base_env.get("PATH", "")]).rstrip(os.pathsep)

    proc = subprocess.run(  # noqa: S603 - the command the guard itself wrote
        ["bash", "-c", command],  # noqa: S607 - bash from PATH, as the harness runs it
        cwd=str(project),
        env=base_env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return Approved(command, proc.returncode, proc.stdout, proc.stderr)


def run_unasked(
    project: Path,
    command: str,
    *,
    env: dict | None = None,
    ack: str | None = None,
    timeout: int = 180,
) -> Approved:
    """Execute a command the chain did NOT turn into a question (HATS-1735).

    The grant road raises no `ask` and rewrites nothing, so :func:`run_approved`
    — which requires both — cannot run it. Same shell and the same ack hygiene
    on purpose: comparing "asked" against "not asked" is only a comparison when
    the two commands meet the same environment.

    Deliberately NOT verifying the verdict: a caller asserts that separately, and
    a runner that re-ran the chain would double every hook's side effects.
    """
    base_env = dict(env) if env is not None else os.environ.copy()
    for key in [k for k in base_env if ACK_FLAG_RE.fullmatch(k)]:
        del base_env[key]
    base_env.pop("AI_HATS_YOLO", None)
    if ack:
        base_env[ack] = "1"
    if "AI_HATS_CONSENT_WRAPPER_CONFIG" not in base_env:
        bin_dir = str(Path(sys.executable).parent)
        base_env["PATH"] = os.pathsep.join([bin_dir, base_env.get("PATH", "")]).rstrip(os.pathsep)

    proc = subprocess.run(  # noqa: S603 - the command under test, spelled by the caller
        ["bash", "-c", command],  # noqa: S607 - bash from PATH, as the harness runs it
        cwd=str(project),
        env=base_env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return Approved(command, proc.returncode, proc.stdout, proc.stderr)


def _matches_tool(matcher: str, tool: str) -> bool:
    """True when a settings.json matcher applies to ``tool``."""
    if not matcher or matcher == "*":
        return True
    try:
        return re.fullmatch(matcher, tool) is not None
    except re.error:
        return matcher == tool


def build_session_settings(
    project: Path, role: str = "assistant", session_id: str = "sid-hooks"
) -> Path:
    """Compose a session and return its materialized settings.json.

    HATS-1170 moved hook wiring out of project-root ``.claude/settings.json``
    into the per-session cache, so the composed chain only exists once a
    session is built.
    """
    from ai_hats.surfaces.claude.provider import ClaudeSurface

    from .sessions import build_session, composition_for

    plan = build_session(project, composition_for(project, role), ClaudeSurface(), session_id)
    return plan.root / "settings.json"


def event_rows(settings: Path, event: str = "PreToolUse") -> list[dict]:
    """The composed gate rows for ``event``, from the manifest beside ``settings``.

    Since HATS-1874 `settings.json` holds one dispatcher entry per event and the
    rows — command, matcher, tag — live here.
    """
    manifest = settings.parent / "hooks.json"
    if not manifest.is_file():
        raise AssertionError(f"no session hook manifest beside {settings}")
    return json.loads(manifest.read_text()).get("hooks", {}).get(event, []) or []


def composed_row(settings: Path, tag: str) -> dict:
    """The one row carrying ``tag``, whichever event it is bound to."""
    manifest = settings.parent / "hooks.json"
    if not manifest.is_file():
        raise AssertionError(f"no session hook manifest beside {settings}")
    rows = [
        row
        for event_rows in json.loads(manifest.read_text()).get("hooks", {}).values()
        for row in event_rows
        if row.get("tag") == tag
    ]
    if len(rows) != 1:
        raise AssertionError(f"expected one row tagged {tag}, got {rows}")
    return rows[0]


def pretooluse_hooks(settings: Path, tool: str = "Bash") -> list[str]:
    """The composed gate commands applicable to ``tool``, in recorded order.

    Read from the session hook manifest beside ``settings``: that is where the
    composed rows live, while ``settings.json`` holds the dispatcher entry that
    executes them (HATS-1874). Commands come back verbatim, so a wiring
    regression still surfaces here.
    """
    if not settings.is_file():
        raise AssertionError(f"no materialized settings.json at {settings}")
    manifest = settings.parent / "hooks.json"
    if not manifest.is_file():
        raise AssertionError(f"no session hook manifest beside {settings}")

    rows = json.loads(manifest.read_text()).get("hooks", {}).get("PreToolUse", []) or []
    return [
        str(row["command"])
        for row in rows
        if isinstance(row, dict)
        and row.get("command")
        and _matches_tool(str(row.get("matcher", "") or ""), tool)
    ]


def hook_runtime_env(
    command: str,
    project: Path,
    env: dict[str, str],
    *,
    settings: Path | None = None,
) -> dict[str, str]:
    """Mirror ``hook_exec._hook_env`` helper injection for direct command execution."""
    run_env = dict(env)
    run_env.setdefault("CLAUDE_PROJECT_DIR", str(project))
    script = Path(command.split()[0])
    if script.is_absolute():
        run_env.setdefault("AI_HATS_HOOK_HOME", str(script.parent))
    hook_lib: Path | None = None
    if settings is not None:
        candidate = settings.parent / "hooks" / "_lib"
        if candidate.is_dir():
            hook_lib = candidate
    if hook_lib is None and script.is_absolute():
        for parent in script.parents:
            candidate = parent / "hooks" / "_lib"
            if candidate.is_dir():
                hook_lib = candidate
                break
    if hook_lib is not None:
        run_env.setdefault("AI_HATS_HOOK_LIB", str(hook_lib))
        existing_py = run_env.get("PYTHONPATH", "")
        parts = [p for p in existing_py.split(os.pathsep) if p]
        if str(hook_lib) not in parts:
            run_env["PYTHONPATH"] = os.pathsep.join([str(hook_lib), *parts])
        journal = hook_lib / "bypass_journal.sh"
        if journal.is_file():
            run_env.setdefault("AI_HATS_BYPASS_JOURNAL", str(journal))
    return run_env


def _run_one(
    command: str,
    payload: str,
    project: Path,
    env: dict,
    cwd: Path | None = None,
    *,
    settings: Path | None = None,
) -> Verdict:
    # `bash -c <path>` execs the file so its shebang picks the interpreter —
    # running `bash <path>` would make bash parse a .py hook as shell.
    run_env = hook_runtime_env(command, project, env, settings=settings)
    proc = subprocess.run(  # noqa: S603 - command comes from our own settings.json
        ["bash", "-c", command],  # noqa: S607 - bash from PATH, as the harness runs it
        input=payload,
        cwd=str(cwd or project),
        env=run_env,
        capture_output=True,
        text=True,
        timeout=20,
    )
    name = command.rsplit("/", 1)[-1]

    # Convention 1: exit 2 blocks, stderr carries the reason.
    if proc.returncode == 2:
        return Verdict("deny", proc.stderr, name)

    # Convention 2: a permissionDecision on stdout. `ask` is a gate too — it
    # routes the call to the user, so treating it as allow reports a guard that
    # escalated as one that waved the command through (HATS-1308).
    out = (proc.stdout or "").strip()
    if out:
        try:
            payload_out = json.loads(out)
        except json.JSONDecodeError:
            payload_out = {}
        hso = payload_out.get("hookSpecificOutput") or {}
        decision = str(hso.get("permissionDecision", "")).lower()
        context = str(hso.get("additionalContext", ""))
        rewritten = hso.get("updatedInput")
        rewritten = rewritten if isinstance(rewritten, dict) else None
        if decision in {"deny", "ask", "allow"}:
            # `allow` is a hook DECIDING, not the chain running out of objections:
            # `hook` names the decider, and stays empty for the default (HATS-1642).
            return Verdict(
                decision,
                str(hso.get("permissionDecisionReason", "")),
                name,
                context,
                rewritten,
            )
        if context or rewritten:
            return Verdict("allow", context=context, updated_input=rewritten)

    return Verdict("allow")


def run_tool_chain(
    project: Path,
    tool: str,
    tool_input: dict,
    *,
    settings: Path,
    env: dict | None = None,
    ack: str | None = None,
    cwd: Path | None = None,
    payload_extra: dict | None = None,
) -> Verdict:
    """Run one ``tool`` call through the project's whole PreToolUse chain.

    ``ack`` names a consent flag to set to ``"1"`` for this run. Every known
    ack flag is stripped first, so an ambient one in the developer's shell can
    never make a test pass by accident.

    ``cwd`` runs the hooks from a subdirectory instead of the project root. A
    gate that resolves a relative path answers differently depending on where
    the call was made, so pinning that answer needs the shell to stand there.
    It arrives BOTH ways Claude Code delivers it — that working directory and
    the payload's own ``cwd`` key (HATS-1856) — because a hook reading the key
    would otherwise pass on the fallback and never exercise the live route.
    ``CLAUDE_PROJECT_DIR`` stays pinned to ``project``, as the harness pins it.

    ``payload_extra`` adds top-level keys the real harness sends and this helper
    otherwise omits — ``session_id``, ``transcript_path``. A gate that reads one
    of them was untestable here, and that gap hid a live bug: the provider's
    session UUID outranking the ai-hats session id (HATS-1634).
    """
    base_env = dict(env) if env is not None else os.environ.copy()
    for key in [k for k in base_env if ACK_FLAG_RE.fullmatch(k)]:
        del base_env[key]
    base_env.pop("AI_HATS_YOLO", None)
    if ack:
        base_env[ack] = "1"

    body: dict = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input}
    if cwd is not None:
        body["cwd"] = str(cwd)
    body.update(payload_extra or {})
    payload = json.dumps(body)

    base_env.setdefault("CLAUDE_PROJECT_DIR", str(project))

    hooks = pretooluse_hooks(settings, tool)
    if not hooks:
        raise AssertionError(f"no {tool} PreToolUse hooks wired in {settings}")

    contexts: list[str] = []
    rewritten: dict | None = None
    allowed_by = ""
    for command_str in hooks:
        verdict = _run_one(command_str, payload, project, base_env, cwd, settings=settings)
        if verdict.context:
            contexts.append(verdict.context)
        if verdict.updated_input is not None:
            rewritten = verdict.updated_input
        if verdict.decision == "allow" and verdict.hook and not allowed_by:
            allowed_by = verdict.hook
        if verdict.gated:
            return Verdict(
                verdict.decision, verdict.reason, verdict.hook, "\n".join(contexts), rewritten
            )
    return Verdict("allow", hook=allowed_by, context="\n".join(contexts), updated_input=rewritten)


def run_chain(
    project: Path,
    command: str,
    *,
    settings: Path,
    env: dict | None = None,
    ack: str | None = None,
    cwd: Path | None = None,
    payload_extra: dict | None = None,
) -> Verdict:
    """Run a Bash ``command`` through the whole PreToolUse chain."""
    return run_tool_chain(
        project,
        "Bash",
        {"command": command},
        settings=settings,
        env=env,
        ack=ack,
        cwd=cwd,
        payload_extra=payload_extra,
    )


def run_agy_dispatch(
    project: Path,
    env: dict,
    *,
    event: str = "PreToolUse",
    tool: str = "Edit",
    tool_input: dict | None = None,
    timeout: int = 60,
) -> subprocess.CompletedProcess[str]:
    """Run one ``tool`` call through agy's whole hook chain, as agy runs it.

    agy composes on the far side of the boundary: one static command per event
    (``DISPATCHER_COMMAND``) runs the session manifest's hooks and then the
    user's, stopping at the first non-zero. So driving the composed chain here
    means running that one production string through a real shell — the exit
    code returned is the chain's verdict, not any single hook's.
    """
    from ai_hats.surfaces.agy.global_hook import DISPATCHER_COMMAND

    payload = json.dumps(
        {"hook_event_name": event, "tool_name": tool, "tool_input": tool_input or {}}
    )
    return subprocess.run(  # noqa: S603 - the production dispatcher string, run as agy runs it
        ["sh", "-c", DISPATCHER_COMMAND, "sh", event, tool],  # noqa: S607 - sh from PATH
        input=payload,
        cwd=str(project),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def run_claude_dispatch(
    project: Path,
    env: dict,
    *,
    event: str = "PreToolUse",
    tool: str = "Bash",
    tool_input: dict | None = None,
    tool_use_id: str | None = None,
    extra: dict | None = None,
    timeout: int = 60,
) -> subprocess.CompletedProcess[str]:
    """Run one ``tool`` call through claude's whole hook chain, as claude runs it.

    The production dispatcher string is what a ``settings.json`` entry holds, so
    driving THAT through a real shell is what makes the run evidence about the
    surface rather than about a Python entry point no host calls — including its
    guard, which refuses when the session pins are missing. ``tool_use_id`` is
    what claude's own payload carries; a test that reads the record by call id
    passes one. ``extra`` is the rest of an event's own fields — a
    notification's type and message.
    """
    from ai_hats.surfaces.claude.channel import DISPATCHER_COMMAND

    document = {"hook_event_name": event, "tool_name": tool, "tool_input": tool_input or {}}
    if tool_use_id is not None:
        document["tool_use_id"] = tool_use_id
    document.update(extra or {})
    payload = json.dumps(document)
    return subprocess.run(  # noqa: S603 - the production dispatcher string, run as claude runs it
        ["sh", "-c", DISPATCHER_COMMAND],  # noqa: S607 - sh from PATH
        input=payload,
        cwd=str(project),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def run_codex_dispatch(
    project: Path,
    env: dict,
    *,
    event: str = "PreToolUse",
    tool: str = "exec",
    tool_input: dict | None = None,
    timeout: int = 60,
) -> subprocess.CompletedProcess[str]:
    """Run one ``tool`` call through codex's whole hook chain, as codex runs it.

    The production dispatcher string is what codex puts in its TOML, so driving
    THAT through a real shell is what makes the run evidence about the surface
    rather than about a Python entry point no host calls.
    """
    from ai_hats.surfaces.codex.hook_dispatcher import DISPATCHER_COMMAND

    payload = json.dumps(
        {"hook_event_name": event, "tool_name": tool, "tool_input": tool_input or {}}
    )
    return subprocess.run(  # noqa: S603 - the production dispatcher string, run as codex runs it
        ["sh", "-c", DISPATCHER_COMMAND],  # noqa: S607 - sh from PATH
        input=payload,
        cwd=str(project),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


#: Stands in for the opencode host: loads the plugin the provider installs and
#: puts one tool call through it. Only the host is faked — the plugin, its
#: decision to spawn, and the dispatcher behind it are the real ones.
_OPENCODE_HOST = """
import plugin from "%(plugin)s";

let handler = null;
await plugin.setup({
  tool: {
    hook: async (name, fn) => {
      if (name === "execute.before") handler = fn;
    },
  },
});
const out = { registered: Boolean(handler), threw: false, message: "" };
if (handler) {
  try {
    await handler({ tool: %(tool)s, input: %(args)s });
  } catch (err) {
    out.threw = true;
    out.message = String((err && err.message) || err);
  }
}
process.stdout.write(JSON.stringify(out));
"""


def run_opencode_dispatch(
    project: Path,
    env: dict,
    *,
    event: str = "PreToolUse",
    tool: str = "bash",
    args: dict | None = None,
    timeout: int = 60,
    runtime: str = "node",
) -> dict:
    """Put one tool call through the REAL opencode plugin, on a real runtime.

    The plugin is the half that had no test of any kind: it decides whether the
    dispatcher is spawned at all, and it is what turns a verdict document into
    the error the host acts on. Driving only the Python shim would measure
    neither.

    Returns the host's view — whether hooks were registered, whether the call
    was thrown out, and with what — plus whatever the plugin put on the console.
    """
    from ai_hats.surfaces.opencode.runtime_hooks import PLUGIN_ASSET, PLUGIN_DIR

    plugin = (
        Path(env["AI_HATS_SESSION_CACHE_DIR"]) / "opencode" / "plugin" / PLUGIN_DIR / PLUGIN_ASSET
    )
    harness = project / "_opencode_host.mjs"
    harness.write_text(
        _OPENCODE_HOST
        % {
            "plugin": plugin.as_uri(),
            "event": json.dumps(event),
            "tool": json.dumps(tool),
            "args": json.dumps(args or {}),
        },
        encoding="utf-8",
    )
    done = subprocess.run(  # noqa: S603 - a fixed runtime and our own harness file
        [runtime, str(harness)],  # noqa: S607 - runtime from PATH, by name
        cwd=str(project),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    said = json.loads(done.stdout) if done.stdout.strip() else {}
    said["console"] = done.stderr
    said["runtime_exit"] = done.returncode
    return said


_FAKE_CLINE = r"""#!/usr/bin/env python3
import json
import os
from pathlib import Path
import subprocess
import sys

if sys.argv[1:] == ["--version"]:
    print("3.0.3")
    raise SystemExit(0)

args = sys.argv[1:]
hooks_dir = Path(args[args.index("--hooks-dir") + 1])
manifest = json.loads((hooks_dir.parent / "hooks.json").read_text())
payload = {
    "hookName": "PreToolUse",
    "preToolUse": {
        "toolName": "run_commands",
        "parameters": {"commands": [os.environ["AI_HATS_CLINE_TEST_COMMAND"]]},
    },
    "workspaceRoots": [os.getcwd()],
}
hook = subprocess.run(
    [str(hooks_dir / "PreToolUse")],
    input=json.dumps(payload),
    env=os.environ.copy(),
    capture_output=True,
    text=True,
    timeout=30,
)
capture = {
    "argv": args,
    "session_id": os.environ["AI_HATS_SESSION_ID"],
    "manifest_session_id": manifest["session"]["id"],
    "pretooluse_tags": [
        entry.get("tag", "") for entry in manifest["hooks"].get("PreToolUse", [])
    ],
    "hook_returncode": hook.returncode,
    "hook_output": json.loads(hook.stdout),
    "hook_stderr": hook.stderr,
}
Path(os.environ["AI_HATS_CLINE_CAPTURE"]).write_text(json.dumps(capture))
"""


def install_cline_surface_venv(
    repo_src: Path,
    target: Path,
    env: dict[str, str],
    *,
    timeout: int = 300,
) -> Path:
    """Install the committed root into a private e2e venv.

    HATS-1826 folded the Cline surface into ai-hats, so the root install IS the
    surface install — there is no second distribution to add.
    """
    uv = shutil.which("uv")
    if uv is None:
        raise AssertionError("uv is required for the Cline surface e2e")
    target.parent.mkdir(parents=True, exist_ok=True)
    created = subprocess.run(  # noqa: S603 - resolved uv executable
        [uv, "venv", "--python", sys.executable, str(target)],
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if created.returncode != 0:
        raise AssertionError(f"Cline e2e venv failed:\n{created.stdout}\n{created.stderr}")
    installed = subprocess.run(  # noqa: S603 - resolved uv executable and local package paths
        [
            uv,
            "pip",
            "install",
            "--python",
            str(target / "bin" / "python"),
            str(repo_src),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    if installed.returncode != 0:
        raise AssertionError(
            f"Cline e2e package install failed:\n{installed.stdout}\n{installed.stderr}"
        )
    return target


def run_cline_hook_session(
    launcher: Path,
    project: Path,
    env: dict[str, str],
    driver_dir: Path,
    *,
    command: str,
    timeout: int = 90,
) -> tuple[subprocess.CompletedProcess[str], dict]:
    """Launch Cline HITL and drive its materialized composed PreToolUse chain."""
    fake_bin = driver_dir / "bin"
    fake_bin.mkdir(parents=True)
    fake_cline = fake_bin / "cline"
    fake_cline.write_text(_FAKE_CLINE)
    fake_cline.chmod(0o755)
    capture_path = driver_dir / "capture.json"
    launch_env = dict(env)
    launch_env["PATH"] = os.pathsep.join([str(fake_bin), launch_env.get("PATH", "")])
    launch_env["AI_HATS_CLINE_CAPTURE"] = str(capture_path)
    launch_env["AI_HATS_CLINE_TEST_COMMAND"] = command

    launched = subprocess.run(  # noqa: S603 - launcher is the installed test fixture
        [str(launcher), "-p", "cline", "-r", "dev-python"],
        cwd=project,
        env=launch_env,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    capture = json.loads(capture_path.read_text()) if capture_path.is_file() else {}
    return launched, capture
