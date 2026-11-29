"""HITL runner: PTY-wrapped interactive Claude session (WrapRunner).

Extracted from runtime.py; shared helpers live in runtime_common."""

from __future__ import annotations

import contextlib
import logging
import os
import select
import sys
import time
import uuid
from types import SimpleNamespace
from collections import deque
from dataclasses import dataclass
from pathlib import Path

from ai_hats_core.layout import ProjectLayout

from typing import TYPE_CHECKING

from .composition_payload import CompositionPayload
from .constants import PINNED_PYTHON

# The session-cache sweep moved to ``environment_recovery`` so it sits
# beside the other recovery passes (bundled and run at the create_session
# chokepoint). Re-exported so existing callers/tests keep importing it from
# ``ai_hats.runtime``.
from .environment_recovery import _sweep_orphan_session_caches  # noqa: F401
from .initial_input import InitialInputInjector
from .pipeline import PipelineConfig, warm
from .pipeline_catalog import FINALIZE_HITL
from .pty_shutdown import (
    _MODIFY_OTHER_KEYS_MODE_2,
    bounded_proc_shutdown,
    emit_terminal_reset,
)
from .pty_tap import NullPtyTap
from .session_identity import SessionIdentity
from .session_artifacts import RunMode, consumed_session_id
from .session_plan import (
    launch,
    plan_session,
    probe_host,
    resumed_session_id,
    run_build_hooks,
    session_record,
)
from .session_run import SessionRun
from .surfaces import LaunchFlags, apply
from .startup_checks import run_startup_checks
from .runtime_common import (
    _TERM_RESET_PRELUDE,
    _ESCAPE_NOTICE,
    _scan_escape,
    _claim_session_cache,
    _claim_surface_child,
    _cleanup_session_cache,
    _print_session_start,
    _print_session_end,
    _finalize_session_basic,
    settled_provider_session_id,
    _flag_sensor_error,
    _run_finalize_hitl,
    FinalizeAborted,
    SUBAGENT_EXIT_ERROR,
    blocking_findings,
    readiness_findings,
    readiness_notices,
    record_refused_run,
    sigint_shield,
    start_event_log,
)
from .startup_notices import (
    StartupNotice,
    candidate_session_notice,
    save_session_diagnostics,
    show_and_hold_startup_notices,
    notices_from_diagnostics,
    startup_record,
    _countdown_hold,
    _startup_hold_seconds,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from ai_hats_observe import Session, SessionManager, SidecarTracer
    from ai_hats_observe.canonical.signals import Blocking, Signal
    from ai_hats_observe.event_log_writer import EventLogWriter

    from .surfaces import MaterializationPlan

    from .pty_tap import PtyTapFactory

logger = logging.getLogger(__name__)


_COLLISION_HINTS = {
    "identical": "exact duplicate of the session plugin — safe to remove",
    "differs": "content differs from the ai-hats version — review: remove or rename",
}


def _collision_hint(c) -> str:
    """The warn list is home-scope only (project collisions auto-heal; home
    stays user-owned by design); the project branch is a defensive fallback
    for a collision the heal unexpectedly left behind."""
    if c.verdict == "managed":
        if c.scope == "home":
            return "ai-hats never manages user-level skills — remove manually if unwanted"
        return "stale ai-hats mirror — auto-heal did not run this start"
    return _COLLISION_HINTS[c.verdict]


def _format_skill_collisions(collisions) -> str:
    """Name the skills Claude Code will register twice this session."""
    lines = [
        f"{len(collisions)} skill(s) will register twice this session "
        "(auto-discovery dir + ai-hats session plugin):"
    ]
    lines.extend(f"  {c.name} at {c.path} — {_collision_hint(c)}" for c in collisions)
    return "\n".join(lines)


def _format_mirror_heal(removed: list[str], trash_root) -> str:
    """Heal note: self-serve recovery — names + trash destination."""
    listed = ", ".join(removed[:6]) + ("" if len(removed) <= 6 else f" (+{len(removed) - 6} more)")
    where = f" — recoverable in trash: {trash_root}" if trash_root else ""
    return (
        f"removed stale ai-hats skills mirror from .claude/skills "
        f"({len(removed)} skill(s): {listed}){where}"
    )


def _broken_hook_refs_text(refs, *, project_dir: Path, ours: bool) -> str:
    """One instruction for the refs of one ownership.

    This text is the only instruction anyone gets — nobody reads the source
    after it — so it answers three questions on its own: what broke and how
    badly, what to run, and what that run changes beyond the repair. It names
    `self init`, not `self update`: the latter reinstalls the harness from
    GitHub, which on an editable install is somebody's working checkout.
    """
    files = ", ".join(sorted({r.settings_file for r in refs}))
    head = (
        f"1 hook in {files} points at a file that is gone"
        if len(refs) == 1
        else f"{len(refs)} hooks in {files} point at files that are gone"
    )
    them = "these entries" if len(refs) > 1 else "this entry"
    lines = [f"{head} — the harness reports an error on every matching tool call:"]
    lines += [f"    {r.event}  →  {r.command}" for r in refs]
    if ours:
        lines += [
            f"    ai-hats wrote {them}, so it can clean up for you:",
            "",
            f"    Fix: cd {project_dir} && ai-hats self init --no-wizard",
            "",
            "    That command also applies any ai-hats migration this project has",
            "    not seen yet, so expect other files under it to change.",
        ]
    else:
        it = "them" if len(refs) > 1 else "it"
        missing = "files" if len(refs) > 1 else "file"
        lines += [
            f"    ai-hats did not write {them} and will not touch {it} —",
            f"    delete {it} yourself, or put the missing {missing} back.",
        ]
    return "\n".join(lines)


# The out-of-band recovery, spelled as in docs/how-to.md and self_location.py.
_REPAIR_CMD = (
    "curl -LsSf https://github.com/muratovv/ai-hats/raw/master/scripts/bootstrap.sh"
    " | bash -s -- --repair"
)


def _venv_is_ai_hats_managed(base: Path) -> bool:
    """True when ``bootstrap.sh --repair`` would rebuild *this* venv.

    Two facts, both required. The venv must live under the framework dir — that is
    exactly what ``--repair`` deletes, and it leaves a user-owned ``AI_HATS_VENV``
    alone (``scripts/bootstrap.sh``). And ai-hats must be installed *into* it: an
    editable install points back at somebody's checkout, which a rebuild from
    GitHub would silently replace — the same reasoning, one file over.
    """
    try:
        prefix = Path(sys.prefix).resolve()
        return prefix.is_relative_to(base.resolve()) and Path(__file__).resolve().is_relative_to(
            prefix
        )
    except OSError:
        return False


def _interpreter_pin_text(running: str, *, venv: str, managed: bool) -> str:
    """Warn note for a venv off the pin; the remedy follows ownership.

    Not ``self update``: it moves the interpreter only when it installs a *new*
    version (that branch builds on ``PINNED_PYTHON``), and on a current sha it
    reuses the venv it is running from — so it is not a remedy anyone can rely
    on. A rebuild always is.
    """
    lines = [
        f"this session runs Python {running}, ai-hats pins {PINNED_PYTHON} — an "
        "interpreter outside the tested matrix, so a failure here reproduces nowhere else.",
        f"    venv: {venv}",
    ]
    if managed:
        lines += [
            "    ai-hats built this venv, so it can rebuild it for you:",
            "",
            f"    Fix: {_REPAIR_CMD}",
            "",
            "    That reinstalls the launcher, drops the managed venv and rebuilds it on",
            f"    Python {PINNED_PYTHON}. The update it runs afterwards also applies any",
            "    ai-hats migration this project has not seen yet.",
        ]
    else:
        lines += [
            "    ai-hats did not build this venv and will not touch it — recreate it",
            f"    on Python {PINNED_PYTHON} yourself, then reinstall ai-hats into it.",
        ]
    return "\n".join(lines)


def interpreter_pin_notices(running: str, *, venv: str, managed: bool) -> list[StartupNotice]:
    """The notice a session off the pin owes its operator, as a function of what
    was read rather than of what `sys` happens to hold.

    The reads live at the call site so a test states the case instead of patching
    the module under it (the test-isolation ratchet, exit INJECT).
    """
    if running == PINNED_PYTHON:
        return []
    return [StartupNotice("warn", _interpreter_pin_text(running, venv=venv, managed=managed))]


@dataclass(frozen=True)
class _PlannedSession:
    cmd: list[str]
    env: dict[str, str]
    meta_prompt: str
    record: dict
    initial_prompt: str | None
    plan: "MaterializationPlan"


class WrapRunner:
    """PTY-proxied CLI wrapper for interactive sessions.

    A brick — receives the ready :class:`CompositionPayload` from
    the integrator compose seam and never touches the composition layer.
    The observe writer handles (``session_mgr``, ``tracer_factory``)
    are injected too — the runner never imports observe at runtime.
    """

    #: The epilogue this runner's sessions end with.
    finalize: PipelineConfig = FINALIZE_HITL
    #: Whether the log follows the main agent's own record; a runner that reads
    #: the main agent off another stream says False.
    follows_main_record: bool = True
    #: Whether a blocking readiness finding refuses the launch; a runner whose
    #: surface can run its own login flow (the TUI) says False.
    refuses_unready: bool = False

    def __init__(
        self,
        layout: ProjectLayout,
        payload: CompositionPayload,
        *,
        session_mgr: "SessionManager",
        tracer_factory: "Callable[[Session], SidecarTracer]",
    ) -> None:
        self.layout = layout
        self.project_dir = layout.root
        self.payload = payload
        self.hooks = payload.hooks
        self.session_mgr = session_mgr
        self.tracer_factory = tracer_factory

    def _resync_managed_hooks(
        self, session: Session | None = None, result=None
    ) -> list[StartupNotice]:
        """Retired: all managed hook surfaces are materialized
        at init/session-build time; no session-start drift net remains."""
        return []

    def _payload_startup_notices(self) -> list[StartupNotice]:
        """What the compose seam carried, surfaced so it hits the read-hold instead
        of a bare pre-launch print the alternate screen buffer eats.

        Two producers, one hold: hooks warnings arrive as bare strings and are
        warnings by construction; composition diagnostics arrive typed
        and keep the level their producer chose.
        """
        return [
            *(StartupNotice("warn", w) for w in self.payload.startup_warnings),
            *notices_from_diagnostics(self.payload.diagnostics),
        ]

    def _check_interpreter_pin(self, *, running: str | None = None) -> list[StartupNotice]:
        """WARN when this venv is not on the pinned interpreter.

        The session IS the venv's python (`$VENV/bin/python -m ai_hats`), so
        `sys.version_info` answers it without reading `pyvenv.cfg`. Never blocks:
        a wrong-version venv still runs, it just runs somewhere untested.
        """
        return interpreter_pin_notices(
            running or "{}.{}".format(*sys.version_info[:2]),
            venv=sys.prefix,
            managed=_venv_is_ai_hats_managed(self.layout.base),
        )

    def _plan_skills(self) -> list[tuple[str, Path]]:
        """Bare skill name and its tree, from the plan. The composer value is absent on -re."""
        plan = self.payload.plan
        if plan is None:
            return []
        leaves: list[tuple[str, Path]] = []
        for skill in plan.skills:
            prefix = "skills::"
            if not skill.name.startswith(prefix):
                raise ValueError(f"not a skill name: {skill.name!r}")
            leaves.append((skill.name[len(prefix) :], skill.path))
        return leaves

    def _check_skill_collisions(self, session: Session) -> list[StartupNotice]:
        """WARN when a composed skill will double-register this session;
        a marker-proven project-scope mirror is auto-healed instead.

        Fail-open — a broken auto-discovery dir must never block launch.
        """
        from .plugin_dir import duplicate_skill_registrations

        try:
            collisions = duplicate_skill_registrations(
                [name for name, _path in self._plan_skills()],
                project_dir=self.project_dir,
                plugin_skills_root=self.layout.cache.session(session.session_id)
                / "plugin"
                / "skills",
                home=Path.home(),
            )
        except OSError as exc:
            logger.debug("skill-collision check failed open: %s", exc)
            return []
        if not collisions:
            return []
        # Every project-scope collision is heal-eligible — a name in
        # project .claude/skills that matches a composed skill is ai-hats-owned
        # (not a user-authoring surface), marker or not. Home scope → warn only.
        healable = [c for c in collisions if c.scope == "project"]
        rest = [c for c in collisions if c not in healable]
        notices: list[StartupNotice] = []
        if healable:
            notices.append(self._heal_managed_mirror(session, healable))
        if rest:
            notices.append(StartupNotice("warn", _format_skill_collisions(rest)))
        return notices

    def _heal_managed_mirror(self, session: Session, healable) -> StartupNotice:
        """Sweep the marker-proven stale mirror pre-spawn. Gated on
        version-skew + hard-delete mode; fail-open. Rationale: task card."""
        from .plugin_dir import drop_legacy_skills_mirror
        from ai_hats_core.safe_delete import hard_delete_mode, session_root

        names = ", ".join(sorted({c.name for c in healable}))
        try:
            if self.hooks.binary_behind_source():
                return StartupNotice(
                    "warn",
                    f"stale ai-hats skills mirror ({names}) not auto-healed — "
                    "installed ai-hats is behind upstream. Run 'ai-hats self update'.",
                )
            if hard_delete_mode():
                return StartupNotice(
                    "warn",
                    f"stale ai-hats skills mirror ({names}) not auto-healed — "
                    "AI_HATS_TRASH_DIR=- would make the removal unrecoverable; "
                    "remove .claude/skills manually or unset it.",
                )
            removed = drop_legacy_skills_mirror(self.project_dir, names={c.name for c in healable})
            if not removed:
                return StartupNotice(
                    "warn",
                    f"stale ai-hats skills mirror ({names}) detected but the sweep "
                    "removed nothing — review .claude/skills manually.",
                )
            text = _format_mirror_heal(removed, session_root())
            session.log_sys(f"skills-mirror heal: {text}")
            return StartupNotice("note", text)
        except Exception as exc:
            logger.warning("skills-mirror heal at session start failed", exc_info=True)
            summary = f"skills-mirror heal failed: {type(exc).__name__}: {exc}"
            session.log_sys(f"skills-mirror heal FAILED — {summary}")
            return StartupNotice("warn", summary)

    def _lint_provider_settings(self, session: "Session") -> list[StartupNotice]:
        """WARN per provider-reported settings pitfall — the surface's
        own warnings print post-spawn where the alt-screen clobbers them.
        Fail-open; the lint itself lives with the surface
        (``Surface.settings_lint_warnings``, docs/session-start-notices.md).
        """
        provider = self.payload.provider
        if provider is None:
            return []
        try:
            findings = provider.settings_lint_warnings(self.layout)
        except Exception as exc:
            logger.warning("provider settings lint at session start failed", exc_info=True)
            session.log_sys(f"provider settings lint FAILED — {type(exc).__name__}: {exc}")
            return []
        if findings:
            session.log_sys(f"provider settings lint: {len(findings)} finding(s)")
        return [StartupNotice("warn", text) for text in findings]

    def _lint_materialization_plan(
        self, session: "Session", plan: "MaterializationPlan | None"
    ) -> list[StartupNotice]:
        """Surface pure plan diagnostics (e.g. agy rule size/budget limits); fail-open."""
        provider = self.payload.provider
        if provider is None or plan is None:
            return []
        try:
            findings = provider.plan_diagnostics(plan)
        except Exception as exc:
            logger.warning("plan diagnostics at session start failed", exc_info=True)
            session.log_sys(f"plan diagnostics FAILED — {type(exc).__name__}: {exc}")
            return []
        if findings:
            session.log_sys(f"plan diagnostics: {len(findings)} finding(s)")
        return notices_from_diagnostics(findings)

    def _probe_readiness(self, session: "Session") -> list[Signal]:
        """Every readiness finding — not logged in, CLI missing, probe
        unavailable. Whether one refuses is ``refuses_unready``'s call
        (docs/glossary.md, *Readiness probe*)."""
        provider = self.payload.provider
        if provider is None:
            return []
        return readiness_findings(provider, os.environ, report=session.log_sys)

    def _refuse_unready(
        self,
        session: "Session",
        refusals: list[Blocking],
        notices: list[StartupNotice],
        *,
        env: dict[str, str],
        tags: dict[str, str] | None,
    ) -> int:
        """Say why, record the run that never launched, and launch nothing."""
        save_session_diagnostics(session.session_dir, "startup", startup_record(notices, 0.0))
        self._hold_before_launch(notices, env=env)
        record_refused_run(
            session,
            refusals,
            role=self.payload.effective_role,
            provider=self.payload.provider.name,
            model="",
            isolation_mode="none",
            tags=tags,
        )
        return SUBAGENT_EXIT_ERROR

    def _lint_env_drift(self, session: "Session") -> list[StartupNotice]:
        """WARN when the editable dev env is stale — uv freezes
        dist-info at sync time, so ``importlib.metadata`` / ``--version`` lie
        after a version bump until ``uv sync``. Fail-open; detection lives in
        :mod:`.env_drift` (gated to the dev checkout there).
        """
        try:
            from . import env_drift

            findings = env_drift.stale_dev_env_warnings()
        except Exception as exc:
            logger.warning("env-drift lint at session start failed", exc_info=True)
            session.log_sys(f"env-drift lint FAILED — {type(exc).__name__}: {exc}")
            return []
        if findings:
            session.log_sys(f"env-drift lint: {len(findings)} finding(s)")
        return [StartupNotice("warn", text) for text in findings]

    @contextlib.contextmanager
    def _serving_hooks(self, provider, session: "Session", env: dict[str, str]):
        """Hold this session's resident hook dispatcher, if its surface has one.

        Fail-open on PURPOSE, and only about speed: every way this can fail
        leaves the settings entry spawning a dispatcher per call, which is the
        same gate reaching the same verdict.
        """
        server = None
        try:
            server = provider.serve_hooks(self.layout, session.session_id, env)
        except Exception as exc:
            logger.warning("resident hook dispatcher did not start", exc_info=True)
            session.log_sys(f"resident hook dispatcher FAILED, spawning per call — {exc!r}")
        if server is None:
            yield
            return
        session.log_sys(f"resident hook dispatcher listening at {server.path}")
        try:
            yield
        finally:
            server.close()

    def _check_broken_hook_refs(self, session: "Session") -> list[StartupNotice]:
        """WARN per settings hook ref pointing at a missing script —
        the harness prints 'No such file or directory' on every matching call,
        with no hint that an ``ai-hats:``-tagged one is ours to reclaim. Reports
        only; the install-time sweep stays the sole deleter. Fail-open.
        """
        try:
            from . import migration_assert

            broken = migration_assert.find_broken_hook_refs(
                self.project_dir, targets=migration_assert.SESSION_SCAN_TARGETS
            )
        except Exception as exc:
            logger.warning("broken-hook-ref scan at session start failed", exc_info=True)
            session.log_sys(f"broken-hook-ref scan FAILED — {type(exc).__name__}: {exc}")
            return []
        if broken:
            session.log_sys(f"broken hook refs: {len(broken)} finding(s)")
        # One instruction per ownership, not per finding: the remedy differs by
        # ownership and only by that.
        notices = []
        for ours in (True, False):
            group = [ref for ref in broken if bool(ref.managed) is ours]
            if group:
                notices.append(
                    StartupNotice(
                        "warn",
                        _broken_hook_refs_text(group, project_dir=self.project_dir, ours=ours),
                    )
                )
        return notices

    def _sweep_consent_store(self, session: "Session") -> None:
        """Clear stale consent tickets once per session.

        Nobody else can. The store's own sweeps ride `mint` and `consume`, so a
        refused ticket sits until the next gated transition — and the agent may
        not `rm` under it, by design. Session start is the engine's turn.
        """
        from ai_hats_library.hooks import consent_ticket

        try:
            dropped = consent_ticket.sweep(self.project_dir)
        except Exception as exc:
            logger.warning("consent-store sweep at session start failed", exc_info=True)
            session.log_sys(f"consent-store sweep FAILED — {type(exc).__name__}: {exc}")
            return
        if dropped:
            session.log_sys(f"consent store: {dropped} stale ticket(s) swept")

    def _check_skill_script_collisions(self, session: "Session") -> list[StartupNotice]:
        """WARN when composed skills contain script filename collisions.
        Returns startup warnings so the hold banner surfaces them to the human before
        the TUI launch.
        """
        try:
            from .skills_dir import find_skill_script_collisions

            # The finder reads ``source_path``; a plan skill's tree is ``path``.
            leaves = [
                SimpleNamespace(name=name, source_path=path) for name, path in self._plan_skills()
            ]
            collisions = find_skill_script_collisions(leaves)
        except Exception as exc:
            logger.warning("skill script collision check at session start failed", exc_info=True)
            session.log_sys(f"skill collision check FAILED — {type(exc).__name__}: {exc}")
            return []
        if collisions:
            session.log_sys(f"skill script collisions: {len(collisions)} finding(s)")
        return [StartupNotice("warn", text) for text in collisions]

    def _hold_before_launch(
        self,
        startup_notices: list[StartupNotice],
        env: dict[str, str] | None = None,
    ) -> None:
        """Show any startup notices and hold before the wrapped TUI spawns.
        Delegates the "notices ⇒ show and wait" policy to
        :func:`show_and_hold_startup_notices`; supplies a Ctrl-C-aware countdown
        as the wait. Ctrl-C propagates — ``run()``'s handler turns it into a clean
        exit (130) that finalizes the session and never spawns the CLI.
        """
        try:
            show_and_hold_startup_notices(
                startup_notices,
                is_tty=self._stdin_is_terminal(),
                sleep=lambda d: self._sleep_countdown(d, announce=bool(startup_notices)),
                env=env,
            )
        except KeyboardInterrupt:
            print("\n\033[1;31m  launch aborted\033[0m")
            raise

    def _stdin_is_terminal(self) -> bool:
        """Whether stdin is a person at a keyboard — the pre-launch hold waits
        on it and reads the Enter that skips the wait."""
        return sys.stdin.isatty()

    @staticmethod
    def _poll_enter(timeout: float) -> bool:
        """Block up to ``timeout`` seconds for the user to press Enter.

        On a TTY, ``select`` waits for stdin to become readable; the terminal is
        still in cooked mode here (the PTY has not spawned), so it reports ready
        only on a complete line — exactly an Enter press. The line is drained so
        the keystroke does not leak into the wrapped TUI's first prompt. Returns
        ``True`` when Enter arrived (skip the wait), ``False`` on timeout. Off a
        TTY there is nothing to read, so it just sleeps the budget and never
        skips — but that path is unreachable in practice (a non-tty start holds
        for 0 s; see ``_startup_hold_seconds``).
        """
        if not sys.stdin.isatty():
            time.sleep(timeout)
            return False
        ready, _, _ = select.select([sys.stdin], [], [], timeout)
        if not ready:
            return False
        sys.stdin.readline()  # drain the Enter line so it doesn't reach the TUI
        return True

    @staticmethod
    def _sleep_countdown(seconds: float, *, announce: bool) -> None:
        """Sleep ``seconds``; when ``announce``, show a live 1-Hz countdown that
        Enter cuts short — Ctrl-C still aborts via the SIGINT that
        propagates out of the wait."""
        whole = int(seconds)
        if not announce or whole <= 0:
            time.sleep(seconds)
            return

        def render(remaining: int) -> None:
            sys.stdout.write(
                f"\r\033[2m  starting in {remaining}s — Enter to skip · Ctrl-C to abort \033[0m"
            )
            sys.stdout.flush()

        _countdown_hold(whole, render=render, poll_skip=WrapRunner._poll_enter)
        sys.stdout.write("\r\033[2K")  # wipe the countdown line before the TUI
        sys.stdout.flush()

    def run(
        self,
        extra_args: list[str] | None = None,
        tags: dict[str, str] | None = None,
        pty_tap_factory: PtyTapFactory | None = None,
    ) -> tuple[int, Session]:
        """Launch a wrapped CLI session with PTY proxying.

        Returns (exit_code, session) so callers that need the session
        artefacts (transcript_path, audit, etc.) get them directly.

        D2 in ADR-0005. ``WrapRunner`` is the **HITL** runner —
        a human is at the keyboard and the role's full composition reaches
        the agent through the plan (``plan_session``). It deliberately has
        **no** ``system_prompt_override`` channel: prompt injection in HITL
        is meaningless and the previously-exposed Optional override was the
        literal trap that made this necessary. Callers needing an explicit
        prompt use ``SubAgentRunner`` (Automate path).

        Role resolution, the first-run ``set_role`` side effect,
        and the ONE composition all happened at the integrator compose seam
        (``composition_seam.build_composition_payload``) — this runner only
        delivers ``self.payload``.
        """
        with SessionRun.create(self.session_mgr) as run:
            return self._run_session(
                run,
                extra_args=extra_args,
                tags=tags,
                pty_tap_factory=pty_tap_factory,
            )

    def _run_session(
        self,
        run: SessionRun,
        *,
        extra_args: list[str] | None,
        tags: dict[str, str] | None,
        pty_tap_factory: PtyTapFactory | None,
    ) -> tuple[int, Session]:
        payload = self.payload
        provider = payload.provider
        provider_name = provider.name
        active_role = payload.effective_role

        # The session-cache sweep + incomplete-version sweep +
        # orphan-version reclaim + this run's liveness-ref write now run inside
        # `create_session` (EnvironmentRecovery), the universal seam both
        # WrapRunner and SubAgentRunner traverse — so the previously
        # WrapRunner-only inline sweeps are gone from here. Create the session
        # before planning so we can key the per-session cache dir on
        # session.session_id.
        session = run.session
        run.defer(
            "session cache",
            lambda: _cleanup_session_cache(self.layout.cache.session(session.session_id)),
        )

        # No override channel on WrapRunner — the payload's composition half
        # is what the surface plans from.
        builder_notices: list[StartupNotice] = []
        result = payload.result
        # a resumed conversation goes on under its own id, which claude then writes to
        claude_session_id = resumed_session_id(extra_args or ()) or str(uuid.uuid4())
        planned = self._session_on_the_plan(
            session, run, extra_args=extra_args, provider_session_id=claude_session_id
        )
        cmd = planned.cmd
        env_map = planned.env
        meta_prompt = planned.meta_prompt
        record = planned.record
        initial_prompt = planned.initial_prompt
        _claim_session_cache(self.layout.cache.session(session.session_id))
        session.init_audit(
            role=active_role,
            provider=provider_name,
            composition=record["composition"],
        )
        # Persist materialized system prompt to
        # <session_dir>/meta_prompt.txt — symmetric with SubAgentRunner
        # (runtime.py ~1091). Exact bytes that reached the provider
        # (placeholder expansion). Saved before hooks / _pty_spawn so
        # the artefact survives early failures.
        session.save_meta_prompt(meta_prompt)
        # The argv the provider built is the only honest answer to
        # "is this id ours?", and the link is persisted here rather than at
        # teardown so a killed session still names its transcript.
        claude_session_id = consumed_session_id(cmd, claude_session_id)
        session.record_provider_session_id(claude_session_id)
        session.save_role_materialization(record)

        session.log_sys(f"Session started: role={active_role}")

        # Log CLI restart gap from previous session (helps judge distinguish
        # restarts from provider stalls).
        self._log_restart_gap(session)

        # The record above IS this environment minus the inherited part — one
        # expression, so the report cannot under-state what the child receives.
        env = {**os.environ, **env_map}

        return self._launch_after_the_record(
            session,
            run,
            cmd=cmd,
            env=env,
            env_map=env_map,
            result=result,
            claude_session_id=claude_session_id,
            builder_notices=builder_notices,
            tags=tags,
            pty_tap_factory=pty_tap_factory,
            initial_prompt=initial_prompt,
            materialization_plan=planned.plan,
        )

    def _session_on_the_plan(
        self,
        session: Session,
        run: SessionRun,
        *,
        extra_args: list[str] | None,
        provider_session_id: str,
    ) -> _PlannedSession:
        """plan → apply → claim → launch → record (ADR-0036 D2–D6)."""
        payload = self.payload
        provider = payload.provider
        if payload.plan is None:
            raise RuntimeError("the seam adapted no composition")
        root = self.layout.cache.session(session.session_id)
        flags = LaunchFlags(
            session_id=session.session_id,
            session_dir=session.session_dir,
            trace_path=str(session.trace_path),
            root_pid=str(os.getpid()),  # Ownership liveness anchor
            provider_session_id=provider_session_id,
            extra_args=tuple(extra_args or ()),
        )
        with provider.execution_context(self.layout):
            plan = plan_session(
                payload.plan,
                provider,
                run_mode=RunMode.HITL,
                policy=payload.policy,
                root=root,
                layout=self.layout,
                host=probe_host(surface=provider, cwd=self.layout.cwd),
            )
            applied = apply(plan)
            run_build_hooks(plan, layout=self.layout)
            provider.claim_resources(plan, flags, layout=self.layout, run=run)
        launched = launch(plan, flags, layout=self.layout)
        record = session_record(
            plan,
            launched,
            applied,
            role=payload.effective_role,
            cwd=str(self.layout.cwd),  # where the pty child runs, not the root
            notes=[d.render() for d in payload.diagnostics],
        )
        return _PlannedSession(
            cmd=list(launched.args or ()),
            env=dict(launched.env),
            meta_prompt=launched.prompt,
            record=record,
            initial_prompt=launched.initial_prompt,
            plan=plan,
        )

    def _launch_after_the_record(
        self,
        session: Session,
        run: SessionRun,
        *,
        cmd: list[str],
        env: dict[str, str],
        env_map: dict[str, str],
        result,
        claude_session_id: str,
        builder_notices: list[StartupNotice],
        tags: dict[str, str] | None,
        pty_tap_factory: PtyTapFactory | None,
        initial_prompt: str | None = None,
        materialization_plan: "MaterializationPlan | None" = None,
    ) -> tuple[int, Session]:
        payload = self.payload
        provider = payload.provider
        provider_name = provider.name
        active_role = payload.effective_role

        # Fail-open session-start drift net for all managed-hook
        # surfaces; reuses the composition above and returns startup notices.
        startup_notices: list[StartupNotice] = []
        startup_notices.extend(builder_notices)
        startup_notices.extend(self._resync_managed_hooks(session, result))
        startup_notices.extend(self._check_skill_collisions(session))
        startup_notices.extend(self._check_skill_script_collisions(session))
        if payload.plan is not None:
            spoken = candidate_session_notice(payload.plan.dsl, payload.plan.hooks)
            if spoken is not None:
                startup_notices.append(spoken)
        startup_notices.extend(self._payload_startup_notices())
        startup_notices.extend(notices_from_diagnostics(session.startup_diagnostics))
        startup_notices.extend(self._lint_provider_settings(session))
        startup_notices.extend(self._lint_materialization_plan(session, materialization_plan))
        readiness = self._probe_readiness(session)
        startup_notices.extend(readiness_notices(readiness))
        startup_notices.extend(self._lint_env_drift(session))
        startup_notices.extend(self._check_broken_hook_refs(session))
        startup_notices.extend(self._check_interpreter_pin())
        self._sweep_consent_store(session)
        refusals = blocking_findings(readiness) if self.refuses_unready else []
        if refusals:
            code = self._refuse_unready(session, refusals, startup_notices, env=env, tags=tags)
            return code, session
        # LAST here on purpose: unlike its fail-open neighbours a
        # refusal does not return, so everything above must speak first. And
        # after the launch record, which is what the gate reads.
        from .composition_seam import startup_compose

        startup_notices.extend(
            run_startup_checks(
                self.project_dir,
                session_dir=session.session_dir,
                # Parsed back out of the env just written, so the gate
                # is judged by the very bytes the children will read — and the
                # composition is handed over rather than composed a second time.
                identity=SessionIdentity.from_env(env_map),
                extra_env=env_map,
                compose=startup_compose(payload),
                plan=payload.plan,
            )
        )

        session.log_sys(f"Launching: {' '.join(cmd)}")
        session.append_audit(f"Launched {provider_name} CLI")

        # Build the finalize pipeline NOW, against the YAML and the step
        # modules this process holds today. Left to the `finally` block (where
        # ``_run_finalize_hitl`` runs), a session that straddles a working-tree
        # update — editable install plus a mid-session ``git pull`` — reads the
        # *new* YAML against the *old* registry; see the StepRegistryError in
        # session 20260527-085647-1, after a concurrent merge landed while the wrap
        # was still alive. This scope later widened: resolving an id now
        # imports its step module too, so warming freezes the modules as well as
        # the file. Fail-open — a session does not end because its epilogue could
        # not be prepared, and the notice says so.
        try:
            warm(self.finalize)
        except Exception as exc:
            logger.warning("%s preload failed", self.finalize.name, exc_info=True)
            summary = f"{self.finalize.name} preload failed: {type(exc).__name__}: {exc}"
            session.log_sys(f"{self.finalize.name} preload FAILED — {summary}")
            startup_notices.append(StartupNotice("warn", summary))

        from . import __version__

        _print_session_start(
            active_role,
            provider_name,
            session.session_id,
            version=__version__,
            channel=payload.channel,
        )

        # PTY proxy via pty.spawn with sidecar trace.
        # Wrap _pty_spawn so SIGINT during the interactive part
        # routes through the finalize chain in the finally block, ensuring
        # the session-end summary (with the all-important session id) is
        # always printed.
        #
        # Finalize is now a three-step chain:
        #   1. _finalize_session_basic — metrics.json, trace stats, smoke
        #   2. finalize-hitl pipeline — make_audit + run_session_end
        #   3. _print_session_end — green summary (outer finally; SIGINT-safe)
        # Each layer's exceptions are isolated so a downstream crash
        # never prevents the session-id print (invariant).
        tracer = self.tracer_factory(session)
        # Started before the surface; closed in _finalize_session_basic. Keyed by
        # where the pty child runs (layout.cwd), never the root: a worktree
        # session's root is the main checkout, where its record never appears.
        event_log = start_event_log(
            provider,
            session,
            cwd=self.layout.cwd,
            provider_session_id=claude_session_id,
            main_record=self.follows_main_record,
        )
        exit_code = 130  # canonical SIGINT default if _pty_spawn raises pre-assignment
        t0 = time.monotonic()
        try:
            # Save structured startup notices to diagnostics.json
            save_session_diagnostics(
                session.session_dir,
                "startup",
                startup_record(
                    startup_notices,
                    _startup_hold_seconds(
                        bool(startup_notices),
                        is_tty=self._stdin_is_terminal(),
                        env=env,
                    ),
                ),
            )
            # Brief pre-launch hold so the start banner + any
            # fail-open startup warning are readable before the TUI clobbers
            # them. Ctrl-C here aborts the launch (caught below → exit 130).
            self._hold_before_launch(startup_notices, env=env)
            with (
                provider.execution_context(self.layout),
                self._serving_hooks(provider, session, env),
            ):
                # The anchor names the cache's real READER. Redundant
                # here (the pty hangup already ties the child to us), but it makes
                # "keep while EITHER owner lives" hold on every runner.
                exit_code = self._spawn_surface(
                    cmd,
                    env,
                    tracer,
                    session=session,
                    event_log=event_log,
                    provider_session_id=claude_session_id,
                    pty_tap_factory=pty_tap_factory,
                    on_spawn=lambda pid: _claim_surface_child(
                        self.layout.cache.session(session.session_id), pid
                    ),
                    initial_prompt=initial_prompt,
                )
        except KeyboardInterrupt:
            exit_code = 130
        finally:
            duration_s = time.monotonic() - t0
            trace_stats: dict = {}
            try:
                # The terminal is back in cooked mode here, so a
                # stray Ctrl-C would land inside whichever step is running.
                with sigint_shield():
                    try:
                        settled_id = settled_provider_session_id(
                            claude_session_id, session.provider_session_ids()
                        )
                        trace_stats = _finalize_session_basic(
                            session,
                            exit_code=exit_code,
                            active_role=active_role,
                            provider_name=provider_name,
                            event_log=event_log,
                            tags=tags,
                            claude_session_id=settled_id,
                            duration_s=duration_s,
                        )
                        try:
                            _run_finalize_hitl(
                                session,
                                config=self.finalize,
                                claude_session_id=settled_id,
                                layout=self.layout,
                                exit_code=exit_code,
                                static_cost_analyzer=payload.static_cost_analyzer,
                                session_factory=payload.session_factory,
                                audit_writer_factory=payload.audit_writer_factory,
                                transcript_resolver=payload.transcript_resolver,
                            )
                        except (Exception, KeyboardInterrupt):
                            # Parity with the sub-agent path — a dead sensor
                            # is recorded in the artifact, not only whispered to a log.
                            logger.error("finalize-hitl pipeline failed", exc_info=True)
                            _flag_sensor_error(session)
                    except FinalizeAborted:
                        exit_code = 130
                    finally:
                        # The summary print is the only thing that surfaces the
                        # session id to the user. It MUST run, even on second
                        # SIGINT, even if every step above failed — an abort
                        # drops the remaining work, never the session id.
                        try:
                            _print_session_end(session, trace_stats=trace_stats)
                        except (Exception, KeyboardInterrupt):
                            logger.warning("session-end print failed", exc_info=True)
                            try:
                                print(f"\n✨ Session {session.session_id} complete!")
                            except (BrokenPipeError, OSError):
                                pass
            except FinalizeAborted:
                exit_code = 130

        return exit_code, session

    def _log_restart_gap(self, session: Session) -> None:
        """If there's a recent previous session, log the gap as a CLI restart event."""
        from datetime import datetime, timezone

        try:
            all_sessions = self.session_mgr.list_sessions()
            # Need at least 2 sessions (current + previous)
            if len(all_sessions) < 2:
                return
            prev = all_sessions[-2]
            # Parse timestamps from session IDs
            fmt = "%Y%m%d-%H%M%S"
            prev_start = datetime.strptime(prev.session_id[:15], fmt).replace(tzinfo=timezone.utc)
            cur_start = datetime.strptime(session.session_id[:15], fmt).replace(tzinfo=timezone.utc)
            gap_secs = int((cur_start - prev_start).total_seconds())
            if gap_secs < 7200:  # Only note restarts within 2 hours
                if gap_secs >= 60:
                    gap_str = f"{gap_secs // 60}m {gap_secs % 60}s"
                else:
                    gap_str = f"{gap_secs}s"
                session.append_audit(f"🔄 CLI restarted — {gap_str} since previous session")
                session.log_sys(f"CLI restart gap: {gap_str}")
        except (ValueError, IndexError, OSError):
            logger.debug("CLI restart-gap detection failed", exc_info=True)

    def _spawn_surface(
        self,
        cmd: list[str],
        env: dict[str, str],
        tracer: SidecarTracer,
        *,
        session: Session,
        event_log: EventLogWriter | None,
        provider_session_id: str,
        pty_tap_factory: PtyTapFactory | None,
        on_spawn: Callable[[int], None],
        initial_prompt: str | None = None,
    ) -> int:
        """Run the surface to its exit and return the session's exit code — on a
        PTY here; the headless holder drives it over pipes instead."""
        del session, event_log, provider_session_id
        provider = self.payload.provider
        self._modify_other_keys = provider is not None and provider.name == "grok"
        return self._pty_spawn(
            cmd,
            env,
            tracer,
            pty_tap_factory=pty_tap_factory,
            on_spawn=on_spawn,
            initial_input=initial_prompt,
        )

    def _pty_spawn(
        self,
        cmd: list[str],
        env: dict[str, str],
        tracer: SidecarTracer,
        pty_tap_factory: PtyTapFactory | None = None,
        on_spawn: Callable[[int], None] | None = None,
        initial_input: str | None = None,
    ) -> int:
        """Spawn a process with PTY for interactive terminal passthrough + sidecar trace.

        ``on_spawn`` is called once with the child's pid, the moment there is
        one — same seam and same spelling as ``subagent_runner._run_surface``,
        where both runners hand it the surface-child claim and neither spawn
        primitive learns what a session cache is. Omitted → no callback, which
        is exactly what an isolated spawn wants.

        Uses ptyprocess so the slave-pty becomes the controlling-tty of the child
        session (TIOCSCTTY in child after setsid). This is required for nested
        programs (e.g. claude → $EDITOR via Ctrl-G) whose pgrp transfer relies on
        kernel-side tcsetpgrp/setpgid against a real ctty. stdlib pty.spawn does
        not call TIOCSCTTY, which broke that path.

        That same ctty is load-bearing for the session-cache sweep: this
        process is the only holder of the pty master, so a SIGKILL here drops
        carrier and the kernel hangs up the surface — which is why the sweep
        may reclaim a dead owner's cache at once without stranding the
        process that reads it. Spawning over pipes, or handing the master fd
        to anyone else, silently retires that guarantee;
        ``test_a_killed_wrappers_surface_child_goes_with_it`` is what notices.
        Sub-agents get NO such guarantee — see ``subagent_runner``.
        """  # comment-length: allow — one injected seam + two kernel contracts
        import select
        import signal
        import termios
        import tty

        from ptyprocess import PtyProcess

        # Pass the per-session env to the child via PtyProcess.spawn's
        # env= rather than mutating os.environ. Mutating os.environ permanently
        # polluted the PARENT process with per-session keys (AI_HATS_SESSION_ID,
        # AI_HATS_ROLE, provider vars) that then leaked into the finalize
        # pipeline, SESSION_END hooks, and any later WrapRunner.run in the same
        # process. The {**os.environ, **env} merge keeps os.environ as the base
        # (callers may pass a partial env), without writing back to it.
        child_env = {**os.environ, **env}

        # Defensive reset of DEC private modes that the previous
        # session may have leaked. Without this, leftover state (notably the
        # kitty-keyboard stack push left by an Ink-based TUI on ungraceful
        # exit) makes Enter encode as `\x1b[13u` in the next session — Claude
        # then treats Enter as Shift+Enter and inserts a newline instead of
        # submitting. Idempotent on a clean terminal.
        sys.stdout.write(_TERM_RESET_PRELUDE)
        if getattr(self, "_modify_other_keys", False):
            # Nested PTY fails grok's tmux device check; mode 2 keeps Enter as CR.
            sys.stdout.write(_MODIFY_OTHER_KEYS_MODE_2)
        sys.stdout.flush()

        # NOTE: os.get_terminal_size() returns (columns, lines), NOT (rows, cols).
        # ptyprocess expects dimensions=(rows, cols). Unpacking blindly would
        # transpose the window — claude TUI then renders into the wrong shape
        # (often a narrow strip) and fails to draw the input box / alt-screen.
        try:
            term_size = os.get_terminal_size()
            rows, cols = term_size.lines, term_size.columns
        except OSError:
            rows, cols = 24, 80

        try:
            proc = PtyProcess.spawn(cmd, dimensions=(rows, cols), env=child_env)
        except FileNotFoundError:
            print(f"Error: '{cmd[0]}' not found. Is it installed?", file=sys.stderr)
            return 127
        except OSError as e:
            print(f"Error: {e}", file=sys.stderr)
            return 1

        if on_spawn is not None:
            try:
                on_spawn(proc.pid)
            except Exception as exc:
                # The child already holds the tty; leaving it there because a
                # bookkeeping callback failed would strand an interactive surface
                # with nobody draining its pty.
                logger.warning("session-cache claim skipped for pid %s: %r", proc.pid, exc)

        # Use raw fd constants (not sys.stdin/stdout.fileno()) so test harnesses
        # that wrap sys.stdin/stdout still pass through to the real terminal —
        # mirrors stdlib pty.spawn behaviour.
        master_fd = proc.fd
        stdin_fd = 0
        stdout_fd = 1
        master_read = tracer.make_master_read()
        stdin_read = tracer.make_stdin_read()

        def _on_winch(_sig, _frm):
            try:
                size = os.get_terminal_size()
                proc.setwinsize(size.lines, size.columns)
            except OSError:
                pass

        prev_winch = signal.signal(signal.SIGWINCH, _on_winch)

        restore_attrs = False
        old_attrs = None
        try:
            old_attrs = termios.tcgetattr(stdin_fd)
            tty.setraw(stdin_fd)
            restore_attrs = True
        except termios.error:
            pass

        # Drop stdin_fd from the read-set on EOF (pytest harness, redirected
        # input) without breaking the loop — child may still be producing
        # output that we need to drain until master EOF.
        read_fds = [master_fd, stdin_fd]
        # Parent escape-hatch state — timestamps of consecutive
        # Ctrl-C presses and the force-exit flag (checked after the finally so
        # a hatch-triggered exit returns 130).
        escape_presses: deque[float] = deque()
        forced_exit = False
        # One PtyTap per session (single creation, fail-open). Null-object
        # default → no None-guards; a composed plugin gets the real tap.
        try:
            self._tap = (
                pty_tap_factory(
                    inject=lambda b: os.write(master_fd, b),
                    # resize drives the CHILD pty window (same call as _on_winch);
                    # local-vs-remote precedence is relay policy.
                    resize=proc.setwinsize,
                    session=tracer.session,
                )
                if pty_tap_factory is not None
                else NullPtyTap()
            )
        except Exception:  # noqa: BLE001 — a bad plugin must never abort the session
            logger.warning("pty_tap factory raised — no tap for this session", exc_info=True)
            self._tap = NullPtyTap()

        def _drop(where: str, exc: BaseException) -> None:
            # Idempotent: swap to a no-op tap (further ops + close are inert) and
            # close the dead one once. A tap fault never breaks the sacred loop.
            dead, self._tap = self._tap, NullPtyTap()
            logger.warning("pty_tap fault in %s — dropped", where, exc_info=exc)
            try:
                dead.close()
            except Exception:  # noqa: BLE001
                logger.warning("pty_tap close failed after %s fault", where, exc_info=True)

        injector = InitialInputInjector(initial_input) if initial_input else None

        try:
            while True:
                try:
                    extra = self._tap.extra_read_fds()
                except Exception as exc:  # noqa: BLE001 — fail-open
                    _drop("extra_read_fds", exc)
                    extra = ()
                sel_fds = [*read_fds, *extra] if extra else read_fds
                sel_timeout = injector.next_timeout() if injector is not None else None
                try:
                    rlist, _, _ = select.select(sel_fds, [], [], sel_timeout)
                except (OSError, select.error):
                    break

                if injector is not None and injector.pending and not rlist:
                    # Select timed out for the injector: the TUI went quiet
                    # (paste the prompt) or the paste just landed (send Enter).
                    chunk = injector.on_tick()
                    if chunk is not None:
                        try:
                            os.write(master_fd, chunk)
                        except OSError:
                            break
                        if chunk == b"\r":
                            tracer.log_sys("initial prompt submitted via PTY injection")

                if master_fd in rlist:
                    try:
                        data = master_read(master_fd)
                    except OSError:
                        break
                    if not data:
                        break
                    if injector is not None and injector.pending:
                        injector.on_output()
                    try:
                        os.write(stdout_fd, data)
                    except OSError:
                        break
                    # OUT tee: bytes already reached the terminal; the tap gets a
                    # copy (never alters local output).
                    try:
                        self._tap.on_output(data)
                    except Exception as exc:  # noqa: BLE001 — fail-open
                        _drop("on_output", exc)

                if stdin_fd in rlist:
                    # Self-heal termios drift on parent stdin.
                    # Production session 175557 captured two consecutive Enter
                    # presses in the same Claude session: first arrived as \r
                    # (working), second as \n (broken submit). Mechanism: the
                    # tmux-pane slave PTY had ICRNL re-enabled by something
                    # mid-session, and the kernel translated the real \r into
                    # \n before our read(). Claude TUI then treated \n as
                    # newline-in-input instead of submit. Restoring raw mode
                    # before each stdin read costs ~2 syscalls and is
                    # idempotent when termios is already raw. Verified via
                    # /tmp/test_icrnl_fix.py: ICRNL=on yields \n; with this
                    # self-heal the same keypress yields \r.
                    if restore_attrs:
                        try:
                            cur = termios.tcgetattr(stdin_fd)
                            if cur[0] & (termios.ICRNL | termios.INLCR | termios.IGNCR):
                                tty.setraw(stdin_fd)
                                tracer.log_sys(
                                    f"Termios drift on stdin (iflag={cur[0]:#x}) — restored raw",
                                )
                        except termios.error:
                            pass
                    try:
                        data = stdin_read(stdin_fd)
                    except OSError:
                        read_fds = [master_fd]
                        continue
                    if not data:
                        read_fds = [master_fd]
                        continue
                    # Count consecutive Ctrl-C. Forward everything up
                    # to the triggering byte (so the 1st/2nd still reach the
                    # child); on the 3rd within the window, withhold it, print
                    # the notice, and break out to the bounded shutdown.
                    forward, triggered = _scan_escape(data, escape_presses, time.monotonic())
                    # Latch forced_exit BEFORE any write: if the forward write
                    # below raises OSError on the very chunk that trips the
                    # hatch, breaking out must still return 130 — never let the
                    # bounded-shutdown SIGKILL surface as 137/124 instead (the
                    # exact mis-report this hatch exists to prevent).
                    if triggered:
                        forced_exit = True
                    if forward:
                        try:
                            os.write(master_fd, forward)
                        except OSError:
                            break
                    if triggered:
                        try:
                            os.write(stdout_fd, _ESCAPE_NOTICE)
                        except OSError:
                            pass
                        break

                for fd in rlist:
                    if fd == master_fd or fd == stdin_fd:
                        continue
                    try:
                        self._tap.on_readable(fd)
                    except Exception as exc:  # noqa: BLE001 — fail-open
                        _drop("on_readable", exc)
                        break
        finally:
            try:
                self._tap.close()
            except Exception:  # noqa: BLE001 — fail-open
                logger.warning("pty_tap close failed", exc_info=True)
            if restore_attrs and old_attrs is not None:
                try:
                    termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_attrs)
                except termios.error:
                    pass
            try:
                signal.signal(signal.SIGWINCH, prev_winch)
            except (ValueError, OSError):
                pass
            # Bounded shutdown — ptyprocess.wait() blocks on
            # os.waitpid(pid, 0) which hangs forever when the child is
            # stuck in macOS exit-pending state (`?Es`, libuv handle
            # leak). Escalate grace → SIGTERM-pgroup → SIGKILL → WNOHANG
            # reap so the parent always returns within bounded time.
            bounded_proc_shutdown(proc)
            # After the child is gone, clear mouse-tracking DECSETs on
            # the OUTER terminal (parent stdout) — prevents raw SGR
            # mouse reports from rendering as text in the surrounding
            # shell when the child crashed without disabling them.
            emit_terminal_reset(stdout_fd)

        # Reported only now: mid-session, stderr would land inside the surface's TUI.
        if tracer.fault is not None:
            print(f"[ai-hats] session trace stopped mid-session: {tracer.fault}", file=sys.stderr)
        if injector is not None and injector.missed:
            # Fail-open by contract: the session ran fine, only the typed
            # first turn never went in — say so where the user can act on it.
            tracer.log_sys("initial prompt NOT injected: TUI readiness cap expired")
            print(
                "[ai-hats] initial prompt was not delivered (TUI never went idle) — "
                "it was never typed; re-run and enter it manually",
                file=sys.stderr,
            )

        # The parent escape-hatch fired (triple Ctrl-C against a
        # wedged child). bounded_proc_shutdown (above) already killed the child,
        # which would otherwise surface as signalstatus=SIGKILL → 137; check
        # forced_exit FIRST so a hatch-triggered exit is the canonical 130
        # (128 + SIGINT), not the shutdown's kill signal.
        if forced_exit:
            return 130
        if proc.exitstatus is not None:
            return int(proc.exitstatus)
        if proc.signalstatus is not None:
            return 128 + int(proc.signalstatus)
        # bounded_proc_shutdown could not confirm clean exit
        # (child stuck in `?Es` — WNOHANG reap returned (0, 0)). Surface
        # this as 124 (GNU coreutils `timeout` convention, also used by
        # SUBAGENT_EXIT_TIMEOUT) instead of silently returning success.
        return 124
