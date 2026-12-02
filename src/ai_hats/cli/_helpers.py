"""Shared helpers used by ≥2 CLI modules."""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import sys
from pathlib import Path
from typing import TYPE_CHECKING, NoReturn


import click
from rich.console import Console

from ..constants import is_debug_mode

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from ai_hats_core.composition import CompositionIncompleteError
    from ..composition_seam import MissingProviderError, RoleNotFoundError
    from ..libraries.models import CheckBindingError
    from ..paths import ProjectConfigError
    from ..processing import ProcessingError
    from ..rack_workspace import NotAnAiHatsProjectError
    from ..surface_registry import UnknownSurfaceError

console = Console()
logger = logging.getLogger(__name__)


_SESSION_OPTIONS = (
    click.option(
        "--provider", "-p", default=None, help="Provider override (see `ai-hats list providers`)"
    ),
    click.option("--role", "-r", default=None, help="Role override"),
    click.option(
        "--model",
        "-m",
        default=None,
        help="Model override, forwarded to the provider as --model.",
    ),
    click.option(
        "--tag",
        "tags_raw",
        multiple=True,
        help="Custom tag k=v for this session (repeatable, max 20). "
        "Stored in metrics.json under 'tags' for later query.",
    ),
)


def session_options(command):
    """The options every session launcher takes the same way — bare ``ai-hats``
    and ``ai-hats headless`` — so the two cannot drift apart."""
    for option in reversed(_SESSION_OPTIONS):
        command = option(command)
    return command


def cwd_scoped(cmd=None, *, exact: bool = False):
    """Mark a repo-mutating Click command as resolving its target project from cwd.

    Sets ``cmd._cwd_scoped`` (``"exact"`` or ``"walk_up"``) and appends an explicit
    scope line to ``cmd.help`` so the contract is visible in source, ``--help``,
    and ``--tree``.
    """
    note = (
        "Scope: anchors strictly at cwd (no parent walk-up; ignores active session)."
        if exact
        else "Scope: resolves project from cwd (ignores active session)."
    )

    def _wrap(command: click.Command) -> click.Command:
        command._cwd_scoped = "exact" if exact else "walk_up"  # type: ignore[attr-defined]
        base = (command.help or "").rstrip()
        command.help = f"{base}\n\n{note}" if base else note
        return command

    if cmd is not None:
        return _wrap(cmd)
    return _wrap


def with_model_flag(model: str | None, args: "Sequence[str]") -> list[str]:
    """Put the model override at the head of a provider's argv.

    The spelling is hardcoded because a registry contract test requires every
    surface to emit ``--model``.
    """
    return [*(["--model", model] if model else []), *args]


def _handle_role_not_found(exc: "RoleNotFoundError") -> NoReturn:
    """Render a `RoleNotFoundError` as a friendly stderr message and exit 2.

    Single source of truth for the unknown-role UX. Reached from the root
    group's dispatch, so it now genuinely covers every surface that
    composes — including ``ai-hats reflect *``, which this docstring claimed
    while ``reflect.py`` caught nothing and shipped a traceback.

    Output contract (asserted by
    ``tests/e2e/test_unknown_role_friendly_error.py``):

    - Names the typo'd role on stderr.
    - Lists every available role one-per-line under an
      ``Available roles:`` header.
    - Hints at ``ai-hats list roles`` for the full table.
    - Exits 2 (Click's UsageError convention).

    No ``Traceback`` ever reaches the user — that's the whole point of
    the typed-exception design and this helper.
    """
    click.echo(f"Error: Role {exc.role!r} not found.\n", err=True)
    click.echo("Available roles:", err=True)
    for name in exc.available:
        click.echo(f"  - {name}", err=True)
    click.echo("\nHint: 'ai-hats list roles' shows the full table.", err=True)
    sys.exit(2)


def _handle_composition_incomplete(exc: "CompositionIncompleteError") -> NoReturn:
    """Render a `CompositionIncompleteError` as friendly stderr + exit 2.

    Role existence is checked ahead of composing only for an explicitly passed
    ``--role``; a role read from ``ai-hats.yaml`` reaches the composer and is
    refused there instead. That is the arm every session without ``-r`` takes,
    and the one a role deleted from the library lands on — unregistered here it
    printed a traceback, which is the fail-open this table exists to remove.
    """
    click.echo(f"Error: {exc}", err=True)
    click.echo("\nHint: 'ai-hats list roles' shows what is available.", err=True)
    click.echo("Pick one with: ai-hats config set -r <role>", err=True)
    sys.exit(2)


def _handle_unknown_provider(exc: "UnknownSurfaceError") -> NoReturn:
    """Render an ``UnknownSurfaceError`` as friendly stderr + exit 2.

    The provider analogue of ``_handle_role_not_found`` for the bare-launch
    surface: names the bad provider, lists registered ones, hints at
    ``ai-hats list providers``. No ``Traceback`` reaches the user. Output
    contract asserted by ``tests/e2e/test_unknown_provider_friendly_error.py``.

    No install instruction: ai-hats does not install surfaces, so the
    only actionable fact is which names do resolve.
    """
    click.echo(f"Error: Provider {exc.name!r} not found.\n", err=True)
    click.echo("Available providers:", err=True)
    for name in exc.available:
        click.echo(f"  - {name}", err=True)
    click.echo("\nHint: 'ai-hats list providers' shows the full table.", err=True)
    sys.exit(2)


def _handle_missing_provider(exc: "MissingProviderError") -> NoReturn:
    """Render a ``MissingProviderError`` as friendly stderr + exit 2.

    The absent-provider analogue of ``_handle_unknown_provider``:
    no name to echo back, so it leads with the remediation command. Output
    contract asserted by ``tests/e2e/test_missing_provider_friendly_error.py``.
    """
    click.echo("Error: no provider configured in ai-hats.yaml.\n", err=True)
    example = exc.available[0] if exc.available else "<provider>"
    click.echo(f"Fix: ai-hats config set -p {example}\n", err=True)
    click.echo("Available providers:", err=True)
    for name in exc.available:
        click.echo(f"  - {name}", err=True)
    click.echo("\nHint: 'ai-hats list providers' shows the full table.", err=True)
    sys.exit(2)


def _handle_no_project(exc: Exception) -> NoReturn:
    """Render a ``ProjectNotFoundError`` as a friendly message + exit 2.

    The resolver no longer falls back to cwd (the stray-ancestor bug), so an
    un-onboarded directory is an ANSWER — point at init instead of a traceback.
    """
    console.print(f"[red]Error[/]: {exc}")
    console.print("cd to your project root, or run [bold]ai-hats init[/] to onboard this one.")
    raise SystemExit(2)


def _handle_bad_project_config(exc: "ProjectConfigError") -> NoReturn:
    """Render a ``ProjectConfigError`` as a friendly message + exit 2.

    The message already names the file and the offending field; what a
    traceback added was the pydantic frames under it.
    """
    console.print(f"[red]Error:[/] {exc}")
    console.print("Fix ai-hats.yaml and re-run.")
    raise SystemExit(2)


def _handle_not_a_project(exc: "NotAnAiHatsProjectError") -> NoReturn:
    """Render a ``NotAnAiHatsProjectError`` as a friendly message + exit 2.

    Lifted verbatim out of ``main_entry`` so it can join the registry
    below; ``main_entry`` still owns the pre-click phase and routes through it.
    """
    console.print(f"[red]Error:[/] {exc}")
    sys.exit(2)


def _handle_processing_error(exc: "ProcessingError") -> NoReturn:
    """A refusal of the candidate processing (ADR-0035 D8) — the message
    already names the term, the candidates or the file."""
    click.echo(f"Error: {exc}", err=True)
    sys.exit(2)


def _handle_check_binding_error(exc: "CheckBindingError") -> NoReturn:
    """A binding that cannot be installed refuses in words, not in a stack.

    The message already carries every fact the composer had (declaring
    component, skill/script, the reason) — what was missing was a renderer:
    composing raises this from ``resolve_checks``, which used to print 63
    lines of traceback and exit 1 on ``ai-hats --dry-run``.
    """
    click.echo(f"Error: {exc}", err=True)
    sys.exit(2)


def _friendly_error_handlers() -> "tuple[tuple[type[Exception], Callable[..., NoReturn]], ...]":
    """The typed errors the CLI renders instead of a traceback, most-specific first.

    Imported lazily: this module loads on every CLI path, the seam does not.
    """
    with catch_broken_install():
        from ai_hats_core.composition import CompositionIncompleteError
        from ..composition_seam import MissingProviderError, RoleNotFoundError
        from ..libraries.models import CheckBindingError, ComponentKeyError
        from ai_hats_core.layout import ProjectNotFoundError

        from ..paths import ProjectConfigError
        from ..processing import ProcessingError
        from ..rack_workspace import NotAnAiHatsProjectError
        from ..surface_registry import UnknownSurfaceError

    return (
        (ProcessingError, _handle_processing_error),
        (RoleNotFoundError, _handle_role_not_found),
        (CompositionIncompleteError, _handle_composition_incomplete),
        (UnknownSurfaceError, _handle_unknown_provider),
        (MissingProviderError, _handle_missing_provider),
        (NotAnAiHatsProjectError, _handle_not_a_project),
        (ProjectNotFoundError, _handle_no_project),
        (ProjectConfigError, _handle_bad_project_config),
        (CheckBindingError, _handle_check_binding_error),
        # A key defect is the same class of message as a binding
        # defect — both are a declared gate that cannot install, and a traceback
        # was removed for the sibling type the same way.
        (ComponentKeyError, _handle_check_binding_error),
    )


def dispatch_friendly_error(exc: BaseException) -> bool:
    """Render ``exc`` through its registered handler (which exits 2), or return False.

    The single opt-out-proof rendering point: surfaces used to catch
    these per call site, so one that forgot — ``cli/reflect.py``, five compose
    sites and no arms — shipped a traceback. Matching is by ``isinstance``:
    ``MissingProviderError`` is itself a ``RuntimeError`` subclass.
    """
    for exc_type, handler in _friendly_error_handlers():
        if isinstance(exc, exc_type):
            handler(exc)
    return False


def exec_claude_with_retro(retro_path: Path, kind: str = "session") -> None:
    """Replace the current process with `claude` preloaded on a retro file.

    Builds an opening prompt that references the retro path and invites the
    user to discuss findings, then `os.execvp`s into the `claude` binary so
    the live chat takes over the terminal. Used by `--interactive` flag on
    `ai-hats session retro`.
    """
    claude_bin = shutil.which("claude")
    if not claude_bin:
        console.print(
            "[red]--interactive: 'claude' binary not found in PATH.[/] "
            "Install Claude Code or run the retro file through your editor.",
        )
        sys.exit(1)

    label = "session retro"
    rel = retro_path
    try:
        rel = retro_path.relative_to(Path.cwd())
    except ValueError:
        pass

    prompt = (
        f"Read {rel} — this is a {label} I just generated. "
        "Walk me through the findings, then we'll decide what to fix."
    )
    console.print(f"[cyan]→ Handing off to claude with {label}: {rel}[/]")
    os.execvp(claude_bin, [claude_bin, prompt])  # noqa: S606


def broken_install_notice(exc: Exception) -> str:
    """The one broken-install notice, rendered for THIS install shape."""
    from .._bootstrap import repair_command

    return (
        f"Inconsistent or broken ai-hats installation ({exc}).\n"
        "Likely cause: package files are out of sync or corrupted.\n"
        f"Repair command: {repair_command()}\n"
        "Debug with: AI_HATS_DEBUG=1, AI_HATS_VERBOSE=1, --debug, --verbose, -v"
    )


class InconsistentInstallError(click.ClickException):
    """Raised when an internal import fails due to a broken or inconsistent install."""

    def __init__(self, exc: Exception) -> None:
        super().__init__(broken_install_notice(exc))

    def show(self, file=None) -> None:
        from ..startup_notices import show_fatal_notice_and_exit

        show_fatal_notice_and_exit(self.format_message(), exit_code=self.exit_code)


def _handle_broken_install_or_die(exc: Exception) -> NoReturn:
    """Handle an ImportError/module AttributeError at the CLI boundary and exit.

    If debug/verbose mode is enabled or the exception is not a broken install symptom,
    re-raises the original exception so the full traceback is displayed.
    Otherwise, renders InconsistentInstallError to stderr and exits with status 1 without a raw traceback.
    """
    from ..self_heal import is_broken_install_exception

    if is_debug_mode() or not is_broken_install_exception(exc):
        raise exc
    err = InconsistentInstallError(exc)
    err.show()
    sys.exit(err.exit_code)


@contextlib.contextmanager
def catch_broken_install():
    """Context manager wrapping CLI lazy imports to catch broken install errors."""
    from ..self_heal import is_broken_install_exception

    try:
        yield
    except Exception as exc:
        if is_broken_install_exception(exc):
            _handle_broken_install_or_die(exc)
        raise


def _assembler(project_dir: Path, *, prefer_cwd: bool = False):
    """The caller resolves the project; this helper only survives the import guard.

    ``prefer_cwd`` is for commands that only READ — see
    ``Assembler.__init__``.
    """
    with catch_broken_install():
        from ..assembler import Assembler

    return Assembler(project_dir, prefer_cwd=prefer_cwd)


def _guard_not_inside_linked_worktree() -> None:
    """Refuse lifecycle ops issued from inside a linked worktree, except those
    designed to be run there (`wt exec`, `wt env`).

    Checks the **raw `Path.cwd()`**, NOT a passed `project_dir`.
    Callers used to hand this `_project_dir()`, which has already HOPPED to the
    main checkout, so `is_inside_linked_worktree` inspected MAIN and
    the guard silently no-op'd from inside a worktree — letting a
    teardown command (`wt merge`/`discard`, `rack transition <id> done`) run
    `git worktree remove --force` on the operator's own cwd. Resolving cwd
    here, once, also keeps the check uncopyable-wrong at the call sites.

    `Path.cwd()` is safe here: the guard runs *before* any teardown, while the
    worktree (and thus cwd) still exists.

    Originally inline in ``wt_create``; lifted to a helper so
    ``wt_merge`` / ``wt_discard`` / ``wt_list`` / ``rack transition`` share it.

    Prints a guidance message and ``sys.exit(1)`` on breach. Returns None
    when CWD is OK (main worktree or non-git path).
    """
    with catch_broken_install():
        from ai_hats_wt import WorktreeManager

    cwd = Path.cwd()
    if WorktreeManager.is_inside_linked_worktree(cwd):
        console.print("[red]Cannot run this command from inside a linked worktree[/]")
        console.print(f"  You are in: {cwd}")
        main_root = WorktreeManager.main_worktree_root(cwd)
        if main_root is not None:
            console.print(f"  Run it from the main checkout: [bold]cd {main_root}[/]")
        else:
            console.print("  Run from the main repo.")
        console.print("  To act on the active worktree without leaving it, use")
        console.print("  [bold]ai-hats wt exec[/] / [bold]ai-hats wt env[/].")
        sys.exit(1)
