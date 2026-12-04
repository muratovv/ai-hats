"""One session on the plan: probe the machine, plan, launch, record (ADR-0036 D2–D6).

Everything here takes the plan's composition half and knows nothing of the
composer's own value — the same path serves whichever processing produced it.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from ai_hats_core.layout import ProjectLayout

from .env import ENV_LIBRARY_DIR
from .materialization import WriteKind
from .session_artifacts import AT_LAUNCH, RunMode, SessionPolicy
from .surfaces import (
    Applied,
    CompositionPlan,
    Executable,
    Host,
    Launched,
    LaunchFlags,
    MaterializationPlan,
    Surface,
    UnknownCapability,
    apply,
    checks_record,
    composition_record,
    context_text,
)

# A real sid is minted by the session manager, which a dry-run must not touch.
# Fixed so reported paths are stable and diffable.
DRY_RUN_SESSION_ID = "dry-run"
DRY_RUN_MATERIALIZE_SESSION_ID = "dry-run-materialize"


def plans(surface: Surface) -> bool:
    """Whether the surface has a planner: every road into a session passes
    ``plan_session``, which refuses one that has none."""
    return type(surface).plan is not Surface.plan


def probe_host(
    environ: Mapping[str, str] | None = None,
    *,
    python: str = sys.executable,
    which: Callable[..., str | None] = shutil.which,
    surface: Surface | None = None,
    cwd: Path | None = None,
) -> Host:
    """The one read of the machine planning is allowed, taken before it.

    Every command the consent gate can wrap is resolved here, whether or not
    the composition asks for it: the host is a fact of the machine, not of the
    role, and a planner that finds no key refuses on its own terms. The
    person's configuration is the surface's own to read — their home from
    ``environ`` (``probe_home``) and this project's settings from ``cwd``
    (``probe_project``) — so both are taken here, for the surface in hand.
    """
    from ai_hats_library.hooks.consent_gate import operations

    from .consent_wrapper import original_lookup_path

    env = os.environ if environ is None else environ
    path = original_lookup_path(env.get("PATH", ""))
    commands = {
        name: Path(found).resolve()  # a link to an inherited wrapper is caught by what it points at
        for name in operations.wrapped_surfaces(operations.REGISTRY)
        if (found := which(name, path=path))
    }
    home = surface.probe_home(env) if surface is not None else None
    # No project directory, no project probe: falling back to the process's own
    # cwd would make a bare probe read whichever tree the caller happens to be in.
    project = surface.probe_project(env, cwd) if surface is not None and cwd is not None else None
    return Host(python=Path(python), path=path, commands=commands, home=home, project=project)


def plan_session(
    composition: CompositionPlan,
    surface: Surface,
    *,
    run_mode: RunMode,
    policy: SessionPolicy,
    root: Path,
    layout: ProjectLayout,
    host: Host,
) -> MaterializationPlan:
    """The surface's plan, with the role's command middleware on a HITL launch.

    A surface without a planner is refused here, before anything is written:
    the runners, the dry-run and ``show-prompt`` all pass through.
    """
    from .consent_wrapper import plan_consent

    if not plans(surface):
        raise RuntimeError(
            f"surface {surface.name!r} does not plan a session; implement Surface.plan"
        )
    supported = surface.supported_capabilities()
    for cap in composition.capabilities:
        if cap.surface == surface.name and cap.key not in supported:
            raise UnknownCapability(cap, supported)
    mode = RunMode(run_mode)
    plan = surface.plan(
        composition, run_mode=mode, policy=policy, root=root, layout=layout, host=host
    )
    # Every provider comes through here, so none of them publishes the catalog.
    from .surfaces import published

    plan = published(plan)
    if mode is RunMode.HITL:
        plan = plan_consent(plan, surface, layout, host)
    return plan


def _tree_mirrors(plan: MaterializationPlan) -> dict[Path, Path]:
    return {
        Path(entry.source).resolve(): entry.target
        for entry in plan.entries
        if entry.kind is WriteKind.COPY_TREE and entry.source is not None and not entry.clone
    }


def _mirrored_executable(mirror: Path, rel: Path, declared_by: str) -> Path:
    script = mirror / rel
    if not script.is_file() or not os.access(script, os.X_OK):
        raise RuntimeError(
            f"build hook {declared_by!r}: mirrored script {script} is not executable"
        )
    return script


def _resolve_build_script(
    run: Executable, plan: MaterializationPlan, mirrors: Mapping[Path, Path], declared_by: str
) -> Path:
    resolved = run.path.resolve()
    for skill in plan.composition.skills:
        skill_root = skill.path.resolve()
        try:
            rel = resolved.relative_to(skill_root)
        except ValueError:
            continue
        mirror = mirrors.get(skill_root)
        if mirror is None:
            raise RuntimeError(
                f"build hook {declared_by!r}: skill {skill.name!r} has no mirror on {plan.surface}"
            )
        return _mirrored_executable(mirror, rel, declared_by)
    if run.declaration_dir is not None:
        bundle_root = run.declaration_dir.resolve()
        try:
            rel = resolved.relative_to(bundle_root)
        except ValueError:
            rel = None
        if rel is not None:
            mirror = mirrors.get(bundle_root)
            if mirror is None:
                raise RuntimeError(
                    f"build hook {declared_by!r}: hook bundle {bundle_root.name!r} "
                    f"has no mirror on {plan.surface}"
                )
            return _mirrored_executable(mirror, rel, declared_by)
    raise RuntimeError(
        f"build hook {declared_by!r}: {run.path} is outside every composed skill "
        "and its declaring hook bundle"
    )


def run_build_hooks(
    plan: MaterializationPlan,
    *,
    layout: ProjectLayout,
    launch_cwd: Path | None = None,
    timeout: float | None = None,
) -> None:
    """Run declared ``kind: build`` hooks in ``expr`` order after ``apply(plan)``.

    Each hook receives a flat JSON manifest of the materialized role on stdin and
    operates inside ``plan.root`` before the harness launches.
    """
    hooks = [
        hook
        for hook in plan.composition.hooks.external
        if hook.app == "build" and hook.at == "materialize"
    ]
    if not hooks:
        return
    from .worktree_hooks import resolve_hook_timeout

    mirrors = _tree_mirrors(plan)
    first_skill_mirror = next(
        (
            mirrors[skill.path.resolve()]
            for skill in plan.composition.skills
            if skill.path.resolve() in mirrors
        ),
        None,
    )
    skills_root = str(first_skill_mirror.parent) if first_skill_mirror is not None else ""
    skills_map = {
        skill.name: {
            "mirror": str(mirrors[skill.path.resolve()]) if skill.path.resolve() in mirrors else "",
            "source": str(skill.path.resolve()),
        }
        for skill in plan.composition.skills
    }
    manifest = {
        "surface": plan.surface,
        "run_mode": plan.run_mode.value,
        "session_root": str(plan.root),
        "library_dir": plan.env.get(ENV_LIBRARY_DIR, ""),
        "skills_root": skills_root,
        "project_dir": str(layout.root.resolve()),
        "launch_cwd": str((launch_cwd if launch_cwd is not None else layout.cwd).resolve()),
        "skills": skills_map,
    }
    payload = json.dumps(manifest)
    budget = resolve_hook_timeout() if timeout is None else timeout
    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    py_bin = str(Path(sys.executable).parent)
    env["PATH"] = f"{py_bin}{os.pathsep}{env['PATH']}" if env.get("PATH") else py_bin

    for hook in hooks:
        if hook.run is None:
            raise RuntimeError(f"build hook {hook.declared_by!r}: missing executable")
        script = _resolve_build_script(hook.run, plan, mirrors, hook.declared_by)
        try:
            proc = subprocess.run(
                [str(script)],
                input=payload,
                text=True,
                capture_output=True,
                timeout=budget,
                env=env,
                cwd=str(plan.root),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError(
                f"build hook {script.name} ({hook.declared_by}) timed out after {budget}s"
            ) from exc
        if proc.returncode != 0:
            detail = proc.stderr.strip() or proc.stdout.strip() or f"exit {proc.returncode}"
            raise RuntimeError(f"build hook {script.name} ({hook.declared_by}) failed: {detail}")


_RESUME_BY_ID = ("--resume", "-r")
_RESUME_FLAGS = (*_RESUME_BY_ID, "--continue", "-c")


def _is_resume(args: Sequence[str]) -> bool:
    return any(arg.partition("=")[0] in _RESUME_FLAGS for arg in args)


def resumed_session_id(args: Sequence[str]) -> str | None:
    """The session id a ``--resume`` in ``args`` names, as written; ``None`` when none.

    claude also takes a search term there, and ``--fork-session`` moves the
    resumed conversation to a new id — neither names the session that will run."""
    if "--fork-session" in args:
        return None
    for i, arg in enumerate(args):
        name, eq, value = arg.partition("=")
        if name not in _RESUME_BY_ID:
            continue
        if not eq:
            value = args[i + 1] if i + 1 < len(args) else ""
        return value if _is_uuid(value) else None
    return None


def _is_uuid(value: str) -> bool:
    try:
        return str(uuid.UUID(value)) == value.lower()
    except ValueError:
        return False


def launch(plan: MaterializationPlan, flags: LaunchFlags, *, layout: ProjectLayout) -> Launched:
    """The pair applied (ADR-0036 D4): argv or option document, and the environment."""
    from .surface_registry import get_surface

    surface = get_surface(plan.surface)
    if flags.claim:
        surface.prepare_launch(plan, flags, layout=layout)
    env = launch_env(plan, surface, flags, layout=layout)
    if plan.run_mode is RunMode.AUTOMATE:
        return surface.automate_launch(plan, flags, env, layout=layout)
    initial_prompt, rest = surface.split_initial_prompt(list(flags.extra_args))
    cmd = surface.get_cli_command(rest)
    cmd.extend(plan.launch.args or ())
    is_resume = _is_resume(flags.extra_args)
    argv = surface.get_cli_launch_args(cmd, flags.provider_session_id or "", is_resume)
    return Launched(
        args=tuple(argv),
        sdk_options=None,
        env=env,
        prompt=context_text(plan),
        initial_prompt=initial_prompt,
    )


def launch_env(
    plan: MaterializationPlan, surface: Surface, flags: LaunchFlags, *, layout: ProjectLayout
) -> dict[str, str]:
    """Everything ai-hats adds to the child's environment: the plan's own,
    then the session's identity and the flags, which override anything
    upstream spelled differently."""
    from ai_hats_observe.session import session_env

    from .constants import ENV_ROOT_PID
    from .session_artifacts import withheld_from_child
    from .session_identity import SessionIdentity

    identity = SessionIdentity(
        id=flags.session_id,
        role=plan.composition.identity,
        provider=surface.name,
        project_dir=layout.root,
        session_dir=flags.session_dir,
        skills_root=str(surface.session_skills_root(layout, flags.session_id) or ""),
        session_cache_dir=str(plan.root),
        dsl=plan.composition.dsl or "",
        launch_cwd=str(flags.work_dir if flags.work_dir is not None else layout.cwd),
    )
    withheld = withheld_from_child() if plan.run_mode is RunMode.AUTOMATE else {}
    env = {
        **withheld,
        **session_env(flags.session_id, flags.trace_path),
        **plan.env,
        **(surface.claim_launch_env(flags.session_dir, layout) if flags.claim else {}),
        **identity.to_env(),
        ENV_ROOT_PID: flags.root_pid,
    }
    if plan.composition.dsl != "re":
        # The child is `{**os.environ, **launch_env}`. An overlay cannot delete a key.
        from .env import ENV_LIBRARY_DIR

        env[ENV_LIBRARY_DIR] = ""
    return env


def session_record(
    plan: MaterializationPlan,
    launched: Launched,
    applied: Applied | None = None,
    *,
    role: str,
    cwd: str = "",
    notes: Sequence[str] = (),
) -> dict:
    """The record ``role_materialization.json`` holds and the dry-run prints:
    the plan, the launch and what application did — bytes stay out."""
    from .consent_wrapper import CONSENT_APP
    from .session_report import consent_row
    from .surface_registry import get_surface

    surface = get_surface(plan.surface)
    materialized = []
    for i, entry in enumerate(plan.entries):
        row: dict[str, object] = {
            "kind": entry.kind.value,
            "target": str(entry.target),
            "source": str(entry.source) if entry.source else None,
            "size": entry.size,
            "digest": entry.digest,
        }
        if applied is not None:
            row["outcome"] = applied.entries[i].outcome.value
            row["files"] = applied.entries[i].files
        materialized.append(row)
    return {
        "role": role,
        "provider": plan.surface,
        "run_mode": plan.run_mode.value,
        "cwd": cwd,
        "policy": {
            "context": plan.policy.context,
            "hooks": plan.policy.hooks,
            "settings": plan.policy.settings,
        },
        "launch": surface.describe_launch(launched),
        "initial_prompt": launched.initial_prompt,
        "env_keys": sorted(launched.env),
        "prompt": str(plan.context) if plan.context is not None else None,
        "materialized": materialized,
        "checks": checks_record(plan),
        "consent": [
            consent_row(h) for h in plan.composition.hooks.external if h.app == CONSENT_APP
        ],
        "notes": list(notes),
        "composition": composition_record(plan.composition),
    }


def render_record(record: dict, *, full: bool = False, prompt_text: str | None = None) -> str:
    from .session_report import render_report

    return render_report(record, full=full, prompt_text=prompt_text)


@dataclass(frozen=True)
class Preview:
    """What ``--dry-run`` shows: the record, and the prompt bytes the agent
    would be handed (outside the record, as ``meta_prompt.txt`` is)."""

    record: dict
    prompt: str


def preview(
    layout: ProjectLayout,
    *,
    role: str | None,
    provider: str | None,
    run_mode: RunMode,
    extra_args: Sequence[str] = (),
    brief: str | None = None,
    model: str | None = None,
    policy: SessionPolicy | None = None,
    materialize: bool = False,
) -> Preview:
    """Plan for a stub root and launch with placeholder flags; write nothing
    unless ``materialize``, which applies the plan to the fixed dry-run root."""
    from .composition_seam import build_preview_payload

    payload = build_preview_payload(layout.root, role=role, provider=provider)
    surface = payload.provider
    if payload.plan is None:
        raise RuntimeError("the seam adapted no composition")
    mode = RunMode(run_mode)
    sid = DRY_RUN_MATERIALIZE_SESSION_ID if materialize else DRY_RUN_SESSION_ID
    root = layout.cache.session(sid)
    plan = plan_session(
        payload.plan,
        surface,
        run_mode=mode,
        policy=policy or SessionPolicy(),
        root=root,
        layout=layout,
        host=probe_host(surface=surface, cwd=layout.cwd),
    )
    flags = LaunchFlags(
        session_id=sid,
        session_dir=root,
        trace_path=AT_LAUNCH,
        root_pid=AT_LAUNCH,
        provider_session_id=AT_LAUNCH,
        extra_args=tuple(extra_args),
        model=model,
        brief=brief,
        claim=False,
    )
    launched = launch(plan, flags, layout=layout)
    applied = None
    notes = [d.render() for d in payload.diagnostics]
    if materialize:
        # A fixed sid means one directory for every run; the sync then starts
        # from nothing, and apply serialises the writes on its own lock.
        if root.exists():
            shutil.rmtree(root)  # safe-delete: ok synthetic dry-run sid
        applied = apply(plan)
        run_build_hooks(plan, layout=layout)
        notes.append(f"materialized session tree written to disk at {root}")
        notes.append(
            f"session tree uses synthetic session_id '{sid}'; real sessions mint their own"
        )
    cwd = str(layout.root) if mode is RunMode.HITL else "<worktree, assigned at launch>"
    record = session_record(
        plan, launched, applied, role=payload.role_expression, cwd=cwd, notes=notes
    )
    return Preview(record=record, prompt=launched.prompt)


__all__ = [
    "DRY_RUN_MATERIALIZE_SESSION_ID",
    "DRY_RUN_SESSION_ID",
    "Preview",
    "launch",
    "launch_env",
    "plan_session",
    "plans",
    "preview",
    "probe_host",
    "render_record",
    "run_build_hooks",
    "session_record",
]
