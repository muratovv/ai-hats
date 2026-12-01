"""Which bytes a bound check runs, and from which root (ADR-0019 D9).

Two modes, one composition. In a session the root is the surface's own mirror of
the composed skills (``Surface.session_skills_root``); outside one it is the
live composed skill. The mirror freezes bytes, not the binding list, so both
modes compose — what differs is only the root each ``ResolvedCheck.script`` is
re-based against.

This module retired the channel's private ``<sid>/checks/`` copy: the mirror has
the same lifetime, one writer and the same TTL, and it holds EVERY composed
skill rather than only the bound ones — so a session that predates a binding
resolves instead of returning CORRUPT until restart.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator

if TYPE_CHECKING:  # pragma: no cover — typing only
    from ai_hats_core import CompositionResult, ResolvedCheck

    from .session_identity import SessionIdentity
    from .surfaces import CompositionPlan


#: ``apps`` in every spelling the YAML parser accepts, plus the retired
#: ``checks`` so a config left on it still composes far enough to hear why it is
#: refused. Line-anchored so ``prechecks:`` is not one; a scan, not a parse —
#: a false positive costs one compose, a false negative disarms a gate.
_CHECKS_KEY = re.compile(rb"""^[ \t]*['"]?(?:apps|checks)['"]?[ \t]*:""", re.MULTILINE)
_WORKFLOW_KIND = re.compile(rb"(?m)^kind:[ \t]*workflow[ \t]*$")


#: "the caller did not supply one" — distinct from ``None``, which is a caller
#: stating there IS no session. Read from the environment only when a binding
#: actually needs rooting, so a project declaring no gates never pays and, more
#: importantly, never REFUSES on an environment it has no use for.
FROM_ENV: Any = object()


class CheckResolutionError(Exception):
    """The check channel cannot be resolved — always a refusal, never a skip."""


def session_identity() -> SessionIdentity | None:
    """What the launching session IS, or ``None`` outside one.

    ``None`` is the live-resolution mode and nothing else; an envelope that is
    present and untrustworthy raises, because reading it as absence would send
    the resolution back to the config this channel must stop asking.
    """
    from .session_identity import SessionIdentity, SessionIdentityError

    try:
        return SessionIdentity.from_env()
    except SessionIdentityError as exc:
        raise CheckResolutionError(f"checks: {exc}") from exc


def session_identity_for(project_dir: Path) -> SessionIdentity | None:
    """The session governing ``project_dir``, in this channel's error type.

    The scoped sibling of :func:`session_identity`, for the consumers that hold
    the project they are gating. Unscoped, a session of ANOTHER project chose
    which bindings fired here, and a role declaring none disarmed the gate in
    silence. Raising stays this module's contract so a torn envelope
    is still a refusal at the consumer, never a skip.
    """
    from .session_identity import SessionIdentityError, identity_for_project

    try:
        return identity_for_project(project_dir)
    except SessionIdentityError as exc:
        raise CheckResolutionError(f"checks: {exc}") from exc


def _plan_checks(
    project_dir: Path,
    identity: SessionIdentity | None | Any,
    app: str,
    point: str | None,
    *,
    plan: CompositionPlan | None = None,
) -> tuple[ResolvedCheck, ...]:
    """Resolve bound workflow checks from the flat plan (fail-closed)."""
    if plan is not None:
        if not plan.hooks.external:
            return ()
        return _checks_from_plan(plan, app, point, identity if identity is not FROM_ENV else None)
    try:
        declared = declares_checks(project_dir)
    except Exception as exc:
        raise CheckResolutionError(
            f"whether any check is declared could not be determined ({type(exc).__name__}): {exc}"
        ) from exc
    if not declared:
        return ()
    if identity is FROM_ENV:
        identity = session_identity()
    role = None if identity is None else (getattr(identity, "role", None) or None)
    from .composition_seam import armed_plan
    from .processing.errors import ProcessingError

    try:
        resolved = armed_plan(project_dir, role)
    except ProcessingError as exc:
        if role is None and "needs an expression" in str(exc):
            return ()
        raise CheckResolutionError(
            f"checks are declared but the role could not be composed ({type(exc).__name__}): {exc}"
        ) from exc
    except Exception as exc:
        raise CheckResolutionError(
            f"checks are declared but the role could not be composed ({type(exc).__name__}): {exc}"
        ) from exc
    if resolved is None:
        return ()
    return _checks_from_plan(resolved, app, point, identity)


def _checks_from_plan(plan, app: str, point: str | None, identity) -> tuple[ResolvedCheck, ...]:
    from ai_hats_core import ResolvedCheck

    from .check_points import _validate_selector
    from .libraries.models import AppBinding
    from .surfaces import home_of, mirror_name

    rows: list[ResolvedCheck] = []
    for hook in plan.hooks.external:
        if hook.on_error is None or hook.run is None or hook.app != app:
            continue
        home = home_of(hook.run, plan.skills)
        if home is not None:
            skill, inside = home
            run = f"{mirror_name(skill)}/{inside.as_posix()}"
        elif hook.run.declaration_dir is not None and hook.run.path.is_relative_to(
            hook.run.declaration_dir
        ):
            bundle = hook.run.declaration_dir
            run = f"{bundle.name}/{hook.run.path.relative_to(bundle).as_posix()}"
        else:
            run = hook.run.path.name
        _validate_selector(
            AppBinding(
                app=hook.app,
                path=(hook.object,) if hook.object else (),
                run=run,
                at=(hook.at,),
                cargo={},
                on_error=hook.on_error.value,
                declared_by=hook.declared_by,
            )
        )
        if point is not None and hook.at != point:
            continue
        rows.append(
            ResolvedCheck(
                app=hook.app,
                path=(hook.object,) if hook.object else (),
                run=run,
                at=(hook.at,),
                cargo={},
                on_error=hook.on_error.value,
                script_path=hook.run.path,
                declared_by=hook.declared_by,
            )
        )
    for check in rows:
        reject_worktree_root(check.script_path, check)
    if identity is None or not rows:
        return tuple(rows)
    bundles = tuple(
        dict.fromkeys(
            hook.run.declaration_dir.name
            for hook in plan.hooks.external
            if hook.run is not None
            and hook.run.declaration_dir is not None
            and home_of(hook.run, plan.skills) is None
            and hook.run.path.is_relative_to(hook.run.declaration_dir)
        )
    )
    mirror = _Mirror(
        root=_mirror_root(identity),
        leaf={mirror_name(skill): mirror_name(skill) for skill in plan.skills},
        hooks_root=Path(identity.session_cache_dir) / "hooks"
        if identity.session_cache_dir
        else None,
        hook_bundles=bundles,
    )
    return tuple(rebase_onto_mirror(check, mirror) for check in rows)


def resolve_carried_checks(
    project_dir: Path,
    app: str,
    *,
    identity: SessionIdentity | None | Any = FROM_ENV,
    compose: Callable[[Path], CompositionResult | None] | None = None,
) -> tuple[ResolvedCheck, ...]:
    """Every row declared under ``app``, re-based onto its root."""
    if compose is None:
        return _plan_checks(project_dir, identity, app, None)
    result, identity = _composed(project_dir, identity, compose)
    if result is None:
        return ()
    checks = tuple(check for check in result.checks if check.app == app)
    if not checks:
        return ()
    return _rooted(result, checks, identity)


def resolve_checks_at(
    project_dir: Path,
    app: str,
    point: str,
    *,
    identity: SessionIdentity | None | Any = FROM_ENV,
    compose: Callable[[Path], CompositionResult | None] | None = None,
    plan: CompositionPlan | None = None,
) -> tuple[ResolvedCheck, ...]:
    """Every row of ``app`` bound to one point, re-based onto its root."""
    if plan is not None or compose is None:
        return _plan_checks(project_dir, identity, app, point, plan=plan)
    result, identity = _composed(project_dir, identity, compose)
    if result is None:
        return ()
    checks = tuple(check for check in result.checks if check.app == app and point in check.at)
    if not checks:
        return ()
    return _rooted(result, checks, identity)


def _rooted(
    result: CompositionResult,
    checks: tuple[ResolvedCheck, ...],
    identity: SessionIdentity | None,
) -> tuple[ResolvedCheck, ...]:
    """Pick the root every one of ``checks`` runs from — the mode split."""
    # D9 clause 4 first, over every binding: a source inside a linked worktree is
    # refused before the mirror is even located, so the message names the tree
    # rather than whatever the surface lookup happens to say.
    for check in checks:
        reject_worktree_root(check.script_path, check)
    if identity is None:
        return checks
    mirror = mirror_for(_mirror_root(identity), result)
    return tuple(rebase_onto_mirror(check, mirror) for check in checks)


@dataclass(frozen=True)
class _Mirror:
    """The session's skill mirror and the standalone-hook mirror beside it.

    Two conventions used to collide here — every surface writes the leaf as
    the composed skill's raw ``name`` while this module re-derived it with
    ``resolve_namespace``, so a namespaced skill (``dev::python`` against
    ``dev/python``) resolved to a directory no surface had written. ``leaf`` maps
    the binding's spelling onto the mirror's, making the mirror the authority.
    """  # comment-length: allow — the divergence is why this type exists

    root: Path
    leaf: dict[str, str]
    hooks_root: Path | None = None
    hook_bundles: tuple[str, ...] = ()


def mirror_for(root: Path, result: CompositionResult) -> _Mirror:
    """The mirror at ``root``, with the leaf spelling this composition dictates.

    Public because the launch report resolves the same way off a root it already
    holds — it must not take a second surface lookup.
    """
    from .libraries.models import resolve_namespace

    return _Mirror(
        root=root,
        leaf={resolve_namespace(skill.name): skill.name for skill in result.skills},
    )


def _mirror_root(identity: SessionIdentity) -> Path:
    """The mirror the session actually wrote — read, not re-resolved.

    The surface decided this once at launch, holding its own provider object.
    Asking the registry again here is what made a gate resolve against claude's
    mirror in a session running under agy; an empty value is that surface saying
    it mirrors nothing, which leaves a binding no bytes and so must refuse.
    """
    if not identity.skills_root:
        raise CheckResolutionError(
            f"checks: the surface running session {identity.id!r} ({identity.provider}) "
            f"mirrors no skills, so a binding has no bytes to run — run outside a session "
            f"or use a surface that materializes skills"
        )
    return Path(identity.skills_root)


def absent_bytes_notice(identity: SessionIdentity | None) -> str:
    """Why a bound script's bytes were not there — the D9 answer, in the
    operator's terms.

    Read off the identity the session carries, never re-derived: the
    surface and the mirror were decided once at launch, and asking the registry
    again here is what made a gate resolve against another surface's mirror.
    """
    if identity is None:
        return (
            "it resolved against the live library, where the file is simply not "
            "there — the declaring component no longer ships it"
        )
    return (
        f"session {identity.id!r} executes bytes frozen at launch: its {identity.provider} "
        f"mirror at {identity.skills_root} holds no such file, and the live library is NOT "
        f"used as a fallback (ADR-0019 D9). Restart the session so it mirrors this binding, "
        f"or run this transition outside a session."
    )


def rebase_onto_mirror(check: ResolvedCheck, mirror: _Mirror) -> ResolvedCheck:
    """The composition names ``{skill, script}``; this picks the root.

    In a session that is the mirror, and a mirror that is not there stays the
    answer — re-resolving live would disarm the isolation (R10).
    """
    from .libraries.models import resolve_namespace

    leaf = mirror.leaf.get(resolve_namespace(check.skill))
    if leaf is not None:
        root = (mirror.root / leaf).resolve()
    elif mirror.hooks_root is not None and check.skill in mirror.hook_bundles:
        root = (mirror.hooks_root / resolve_namespace(check.skill)).resolve()
    else:
        raise CheckResolutionError(
            f"checks: {check.declared_by!r} binds {check.skill}/{check.script}, but no "
            f"composed skill or standalone hook bundle answers to {check.skill!r} — "
            f"the mirrors under {mirror.root} can hold no directory for it"
        )
    script_path = (root / check.script).resolve()
    if not script_path.is_relative_to(root):
        raise CheckResolutionError(
            f"checks: {check.declared_by!r} binds {check.skill}/{check.script}, which "
            f"resolves to {script_path} — outside this session's mirror root {root}"
        )
    # The one place both paths exist at once. Keeping the live one
    # does not soften R10 — nothing re-resolves against it — it only lets a
    # refusal say whether the frozen bytes still match the library's.
    return replace(check, script_path=script_path, source_path=check.script_path)


def reject_worktree_root(script_path: Path, check: ResolvedCheck) -> None:
    """D9 clause 4: a linked worktree is never a resolution root — a gate must
    not run the half-written copy of itself that lives on the branch it judges.

    Guards the path the COMPOSITION resolved, in both modes and before the root
    is picked: a snapshot copies whatever ``source_path`` points at, so checking
    the rebased path would leave a session started inside a worktree running
    that branch's frozen bytes — and would inspect the cache root, which is
    outside every checkout and therefore never inside anything.
    """  # comment-length: allow — clause 2 not discharging clause 4 is the whole point
    for parent in script_path.parents:
        marker = parent / ".git"
        if not marker.exists():
            continue
        if marker.is_dir():
            return  # a main checkout — the ordinary case
        if not _is_worktree_marker(marker, check):
            continue  # a submodule; the enclosing checkout is still to come
        raise CheckResolutionError(
            f"checks: {check.declared_by!r} binds {check.skill}/{check.script} to "
            f"{script_path}, inside the linked worktree {parent} — a worktree is never a "
            f"resolution root (ADR-0019 D9 clause 4)"
        )


def _is_worktree_marker(marker: Path, check: ResolvedCheck) -> bool:
    """A ``.git`` FILE is a linked worktree OR a submodule working tree.

    Git writes the admin dir as ``<common>/worktrees/<id>`` for the first and
    ``<common>/modules/<path>`` for the second, so the segment above the target
    separates them from one file read — no ``rev-parse`` subprocess in the
    in-lock path, and an answer even where git would refuse to give one. A
    submodule is a vendored dependency, not a task branch, so it resolves.
    """  # comment-length: allow — the layout IS the discriminator
    try:
        text = marker.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise CheckResolutionError(
            f"checks: {check.declared_by!r} binds {check.skill}/{check.script} under {marker}, "
            f"which cannot be read ({exc}) — so whether that is a linked worktree cannot be "
            f"told, and D9 clause 4 cannot be honoured"
        ) from exc
    for line in text.splitlines():
        if line.startswith("gitdir:"):
            return Path(line.partition(":")[2].strip()).parent.name == "worktrees"
    raise CheckResolutionError(
        f"checks: {check.declared_by!r} binds {check.skill}/{check.script} under {marker}, a "
        f".git file carrying no 'gitdir:' line — whether that is a linked worktree cannot be told"
    )


# `_guard_topology` was retired. It existed to NAME the divergence between
# the packaged catalog ai-hats validated against and the topology the kernel ran
# — and could do nothing else, because it could not tell a typo from a point
# addressed to a sibling backlog. Both halves are gone with the catalog: the
# owner of a topology now filters its own points (ADR-0019 D11).


def _library_roots(project_dir: Path) -> list[Path]:
    """The roots a composition could draw a declaration from — every one of them.

    Derived exactly the way ``Assembler`` derives them, ``local_libraries``
    included: a root the probe cannot see hides a binding that composes for
    real, and the probe then reports "nothing declared" (R3). Not re-pointing
    here would not keep a worktree from being a resolution root — the assembler
    re-points during the compose regardless; it would only blind the probe. D9
    clause 4 is enforced where it can be, in ``reject_worktree_root``.
    """  # comment-length: allow — this divergence was the HYP-078 hole, twice
    from .library_paths import build_library_paths, worktree_local_libraries
    from .models import ProjectConfig
    from .paths.constants import PROJECT_CONFIG

    config = ProjectConfig.from_yaml(project_dir / PROJECT_CONFIG)
    return build_library_paths(
        project_dir,
        config_paths=config.library_paths,
        local_libraries=worktree_local_libraries(project_dir),
    )


def _declares_workflow(root: Path) -> bool:
    """A flat ``hooks/**/*.yaml`` with ``kind: workflow`` is a binding the old catalogs no longer hold."""
    from .paths.constants import LIBRARY_LAYERS

    bases = [root]
    if root.is_dir():
        bases.extend(root / name for name in LIBRARY_LAYERS if (root / name).is_dir())
    for base in bases:
        hooks = base / "hooks"
        if not hooks.is_dir():
            continue
        for dirpath, _dirnames, filenames in os.walk(hooks, onerror=_reraise, followlinks=True):
            for filename in filenames:
                if not filename.endswith((".yaml", ".yml")):
                    continue
                if _WORKFLOW_KIND.search(Path(dirpath, filename).read_bytes()):
                    return True
    return False


def declares_checks(project_dir: Path) -> bool:
    """Whether any library in reach declares a check binding.

    A byte scan, not a parse, so a project with no bindings does not compose on
    every transition (S3). Old catalogs declare ``apps:`` / ``checks:``; a flat
    library declares the same binding as ``kind: workflow`` under ``hooks/``.
    """
    for root in _library_roots(project_dir):
        for kind in ("traits", "roles"):
            base = root / kind
            if not base.is_dir():
                continue
            for config in _component_configs(base):
                data = config.read_bytes()
                # memchr throws out files carrying neither word before the regex
                if (b"apps" in data or b"checks" in data) and _CHECKS_KEY.search(data):
                    return True
        if _declares_workflow(root):
            return True
    return False


def _component_configs(base: Path) -> Iterator[Path]:
    """Every ``config.yaml`` under ``base``, through symlinked directories too.

    ``find_component_dir`` reaches a symlinked trait via ``is_dir()``, which
    follows, so a component shared by symlink composes for real; a scan that
    stops at the link would report its declaration as absent. ``os.walk`` is the
    3.11-compatible way to follow — ``Path.rglob(recurse_symlinks=…)`` is 3.13+.
    Errors are raised, never walked past: an unreadable subtree may hold the
    declaration, so skipping it would answer ``False`` without knowing.
    """  # comment-length: allow — both halves are silent-skip holes this closed
    seen: set[tuple[int, int]] = set()
    _unvisited(base, seen)
    for dirpath, dirnames, filenames in os.walk(base, onerror=_reraise, followlinks=True):
        # Following links buys their cycles; identity, not path, ends the walk.
        dirnames[:] = [name for name in dirnames if _unvisited(Path(dirpath, name), seen)]
        if "config.yaml" in filenames:
            yield Path(dirpath, "config.yaml")


def _unvisited(directory: Path, seen: set[tuple[int, int]]) -> bool:
    info = directory.stat()
    key = (info.st_dev, info.st_ino)
    if key in seen:
        return False
    seen.add(key)
    return True


def _reraise(exc: OSError) -> None:
    raise exc


def _composed(
    project_dir: Path,
    identity: SessionIdentity | None | Any,
    compose: Callable[[Path], CompositionResult | None],
) -> tuple[CompositionResult | None, SessionIdentity | None]:
    """Injected-compose path for unit tests."""
    result = compose(project_dir)
    resolved_identity = None if identity is FROM_ENV else identity
    if result is not None and result.errors:
        reported = "; ".join(str(e) for e in result.errors)
        raise CheckResolutionError(
            f"checks are declared but composing role {result.name!r} reported "
            f"{reported} — a gate cannot be installed from a broken composition"
        )
    return result, resolved_identity


__all__ = [
    "CheckResolutionError",
    "declares_checks",
    "resolve_carried_checks",
    "resolve_checks_at",
    "session_identity",
]
