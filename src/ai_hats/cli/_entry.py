"""The composition root — the only home of ``resolve_project`` and ``project_at``.

Its importers are the process entry points, and only them: the deny-by-default
pin in tests/test_import_hygiene.py holds the door, so a deep module importing
this one goes red. ``project.py`` deliberately ships the TYPE without the
factory — deep code declares ``project: Project`` and receives it; the
Assembler precedent (built four times by one ``ai-hats init``) is the disease
this split prevents.
"""

from __future__ import annotations

import logging
import os
import warnings
from pathlib import Path
from typing import Mapping

import click
from ai_hats_core.layout import (
    ForeignPinPolicy,
    ProjectLayout,
    ProjectNotFoundError,
    pin_is_foreign,
    resolve_root,
)

from ..config.project import ProjectConfig
from ..env import AI_HATS_PROJECT_DIR_ENV, ENV_AI_HATS_VENV
from ..paths import PROJECT_CONFIG, ProjectConfigError, builtin_library_layers
from ..project import Project
from ..session_identity import SessionIdentity
from ..version_refs import read_current_sha

logger = logging.getLogger(__name__)


def resolve_project(
    start: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> Project:
    """Build the process's ONE ``Project`` (session-scoped: readers & hooks).

    Inside a live session the value is DESERIALIZED, never re-derived (R6): the
    envelope's ``project_dir`` wins over any filesystem walk, so the historical
    resolvers cannot diverge here — they are not consulted at all. An envelope
    that is present but unreadable raises rather than falling back: "no
    session" and "a session we cannot read" are different answers.

    Repo-mutating CLI commands MUST NOT call this — they call
    :func:`resolve_project_from_cwd`, :func:`resolve_project_from_cwd_lenient`,
    or :func:`anchor_cwd` so mutations always follow ``cwd``.
    """
    env = dict(os.environ if environ is None else environ)
    root = _resolve_root(start, env)
    return _assemble(root, _load_config(root), env, cwd=_resolve_cwd(start, root))


def resolve_project_from_cwd(
    start: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> Project:
    """Build ``Project`` structurally from ``cwd``, ignoring ``AI_HATS_SESSION_IDENTITY``.

    Used by repo-mutating CLI commands (``config set``, ``wt create/merge/discard``,
    ``reflect *``, ``session retro``): always resolves via worktree-hop → bounded
    walk-up from ``cwd``, never from a parent session's launch path. Foreign
    ``AI_HATS_DIR`` / ``AI_HATS_VENV`` / ``AI_HATS_PROJECT_DIR`` pins are dropped
    by scoped trust.
    """
    env = dict(os.environ if environ is None else environ)
    root = _resolve_root_from_cwd(start, env)
    return _assemble(root, _load_config(root), env, cwd=_resolve_cwd(start, root))


def resolve_project_lenient(
    start: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> Project:
    """Session-scoped lenient ``Project`` for diagnostics (e.g. ``config status``).

    Degrades to ``cwd`` on ``ProjectNotFoundError`` and default ``ProjectConfig``
    on ``ProjectConfigError`` — both announced on stderr.
    """
    return _lenient(resolve_project, _resolve_root, start, environ)


def resolve_project_from_cwd_lenient(
    start: Path | None = None,
    environ: Mapping[str, str] | None = None,
) -> Project:
    """Cwd-scoped lenient ``Project`` for repair commands (``self update``, ``do_bump``).

    Ignores ``AI_HATS_SESSION_IDENTITY`` on every branch, including config-error
    recovery, and degrades to ``cwd`` / default ``ProjectConfig`` with stderr warnings.
    """
    return _lenient(resolve_project_from_cwd, _resolve_root_from_cwd, start, environ)


def _lenient(
    resolver, root_resolver, start: Path | None, environ: Mapping[str, str] | None
) -> Project:
    env = dict(os.environ if environ is None else environ)
    try:
        return resolver(start, environ)
    except ProjectNotFoundError:
        root = start or Path.cwd()
        click.echo(
            f"Warning: no ai-hats project above {root} — answering for this directory.",
            err=True,
        )
        return _assemble(root, _load_config(root), env)
    except ProjectConfigError as exc:
        root = root_resolver(start, env)  # it resolved; the config is what failed
        click.echo(f"Warning: {root / PROJECT_CONFIG} will not load — using defaults.", err=True)
        click.echo(f"  {exc}", err=True)
        return _assemble(root, ProjectConfig(), env, cwd=_resolve_cwd(start, root))


def anchor_cwd(start: Path | None = None) -> Path:
    """Anchor strictly at ``cwd`` — no worktree-hop, no parent walk-up, no session envelope.

    Used by ``self init`` ("Initialize ai-hats in the current directory").
    """
    here = _live_start(start)
    return here.expanduser().resolve()


def _live_start(start: Path | None) -> Path:
    if start is not None:
        return start
    try:
        here = Path.cwd()
        here.stat()
        return here
    except OSError as exc:  # the worktree under our feet was torn down
        raise DeadCwdError() from exc


def _resolve_cwd(start: Path | None, root: Path) -> Path:
    """Where the process stands, resolved once here with the root (ADR-0026 D2).

    Reachable with a dead cwd only through the envelope: the walk raised
    ``DeadCwdError`` before this. A hook whose worktree was torn down under it
    then stands at the root, and the log says so.
    """
    if start is not None:
        return start.expanduser().resolve()
    try:
        return Path.cwd().resolve()
    except OSError as exc:
        logger.warning("cwd is gone (%s) — standing at the project root %s", exc, root)
        return root


def _resolve_root(start: Path | None, env: Mapping[str, str]) -> Path:
    identity = SessionIdentity.from_env(env)
    if identity is not None:
        return Path(identity.project_dir)
    return _resolve_root_from_cwd(start, env)


def _resolve_root_from_cwd(start: Path | None, env: Mapping[str, str]) -> Path:
    return resolve_root(_live_start(start), env, on_foreign_pin=ForeignPinPolicy.WARN_AND_IGNORE)


def project_at(root: Path, environ: Mapping[str, str] | None = None) -> Project:
    """The ``Project`` AT ``root`` — no walk, no envelope.

    For a caller that already holds the root and may mean a project other than the
    session's own: rack hands the integrator its resolved root, and ``--tasks-dir``
    can point at a backlog owner the envelope does not name. ``resolve_project``'s
    envelope-wins rule would answer the wrong project there.
    """
    env = dict(os.environ if environ is None else environ)
    return _assemble(root, _load_config(root), env)


def _assemble(
    root: Path, config: ProjectConfig, env: Mapping[str, str], *, cwd: Path | None = None
) -> Project:
    layout = ProjectLayout.compute(root, env, ai_hats_dir=config.ai_hats_dir, cwd=cwd)
    return Project(
        layout=layout,
        config=config,
        venv=_venv(layout, config, env),
        library_paths=_library_layers(layout, config),
    )


class DeadCwdError(click.ClickException):
    """The current working directory no longer exists.

    Commonly: the linked worktree you were standing in was just torn down by
    `rack transition <id> done` / `wt merge`. Resolving the project root from a
    removed cwd would otherwise crash (`Path.cwd()` → FileNotFoundError on
    macOS) or, on Linux where `os.getcwd()` can return a stale path string,
    silently fall through to a cwd fallback and resurrect a phantom `.agent/`
    tracker. Fail loud instead and point the operator back to a real directory.
    """

    def __init__(self) -> None:
        super().__init__(
            "Current directory no longer exists (a worktree you were in may "
            "have just been removed). cd to your project root and re-run."
        )


def _load_config(root: Path) -> ProjectConfig:
    """The full reader, with its migrations and fail-loud-on-newer.

    A bare project is defaults, not an error — ``init`` runs before any yaml
    exists.
    """
    return ProjectConfig.from_yaml(root / PROJECT_CONFIG)


def _venv(layout: ProjectLayout, config: ProjectConfig, env: Mapping[str, str]) -> Path:
    """env (under the pin's scoped trust) > config.venv_path > the current managed version > default.

    The launcher mirrors this chain in bash; parity is held by a conformance
    test, not shared code.
    """
    raw = env.get(ENV_AI_HATS_VENV)
    if raw:
        pin = env.get(AI_HATS_PROJECT_DIR_ENV)
        if pin_is_foreign(pin, layout.root):
            warnings.warn(
                f"{ENV_AI_HATS_VENV}={raw!r} is pinned to project {pin!r} — foreign to "
                f"{layout.root}; ignoring the leaked session pin.",
                stacklevel=2,
            )
        else:
            return Path(raw).expanduser()
    from ..processing.errors import ProcessingError
    from ..processing.slots import machine_venv

    try:
        local_venv = machine_venv(layout.base / "local.yaml")
    except ProcessingError as exc:
        raise ProjectConfigError(str(exc)) from exc
    configured_venv = local_venv or config.venv_path
    if configured_venv:
        candidate = Path(configured_venv).expanduser()
        return candidate if candidate.is_absolute() else layout.root / candidate
    sha = read_current_sha(layout.versions)
    if sha is not None:
        return layout.versions.dir(sha)
    return layout.default_venv


def _library_layers(layout: ProjectLayout, config: ProjectConfig) -> tuple[Path, ...]:
    """Builtin layers first (lowest priority), then the project's extra roots."""
    extra = []
    for raw in config.library_paths:
        candidate = Path(raw).expanduser()
        extra.append(candidate if candidate.is_absolute() else layout.root / candidate)
    # cwd handed down, not re-read: the layout resolved it once, dead or alive
    return (*builtin_library_layers(layout.root, cwd=layout.cwd), *extra)
