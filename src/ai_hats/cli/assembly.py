"""Role-assembly commands: init, set, customize, status, bump.

``rollback`` was removed — ``config set`` is yaml-only, ``init`` /
``bump`` only touch git-tracked scaffold files (``./CLAUDE.md`` / ``.gitignore``)
and the gitignored canonical aggregator, so ``git checkout`` is the recovery
path documented in the v0.7 CHANGELOG.
"""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator

import click
from ai_hats_core import LockTimeoutError, file_lock
from rich.tree import Tree

from ai_hats_core.layout import ProjectNotFoundError

from ..config import Channel
from ..config.project import ProjectConfig
from ..initialization import InitConfigUnreadableError, InitRefusedError
from ..paths import PROJECT_CONFIG, ProjectConfigError
from ..session_policy import InitOutcome, InitRunParams
from ._entry import resolve_project, resolve_project_lenient
from ._helpers import _assembler, console

if TYPE_CHECKING:
    from ..surfaces import Surface


@contextmanager
def _config_lock(path: Path) -> Iterator[None]:
    """Serialize customize's read-modify-write (lost-update race)."""
    try:
        with file_lock(path):
            yield
    except LockTimeoutError as e:
        console.print(f"[red]{e}[/]")
        raise SystemExit(1) from e


def _stdin_is_tty() -> bool:
    """Indirection over ``sys.stdin.isatty()`` so tests can monkeypatch it."""
    return sys.stdin.isatty()


def _detected_providers() -> list[str]:
    """Providers whose home-config directory exists on the host.

    Asks every registered surface, through the surface-agnostic
    `detect_surface_presence(name)`. Returns matches in deterministic order.
    """
    from ..surface_registry import detect_surface_presence, surface_names

    detected: list[str] = []
    for name in surface_names():
        if detect_surface_presence(name):
            detected.append(name)
    return detected


def _wizard_provider_prompt(
    detected: list[str],
    *,
    prompt: Callable[..., str] | None = None,
    installed_lookup: Callable[[str], bool] | None = None,
    provider_lookup: Callable[[str], Any] | None = None,
) -> str:
    """Interactive numbered menu for provider selection.

    Every provider whose config dir exists is marked ``detected``. A click
    default is pre-selected ONLY when exactly one provider is detected — when
    zero or several are present the choice is ambiguous, so the user picks
    explicitly rather than silently inheriting the dict-first provider.
    """
    from ..surface_registry import get_surface, is_surface_installed, surface_names

    home = Path.home()
    names = surface_names()
    ask = prompt or click.prompt
    installed_lookup = installed_lookup or is_surface_installed
    provider_lookup = provider_lookup or get_surface

    console.print("[bold]Choose provider:[/]")
    for idx, name in enumerate(names, start=1):
        markers: list[str] = []
        installed = installed_lookup(name)
        if name in detected:
            dirs: list[str] = []
            if installed:
                try:
                    dirs = provider_lookup(name).detected_home_dirs()
                except Exception as exc:  # noqa: BLE001 - a marker must not break the menu
                    console.print(f"  [dim]({name}: cannot name its home dirs: {exc})[/]")
            found_dir = next((d for d in dirs or [f".{name}"] if (home / d).is_dir()), f".{name}")
            markers.append(f"detected — found ~/{found_dir}")

        if not installed:
            # Every known surface ships inside ai-hats, and the
            # wizard installs nothing — so this reads as a broken install, not a
            # pending one.
            markers.append("not installed")

        marker_str = f" [dim]({', '.join(markers)})[/]" if markers else ""
        console.print(f"  {idx}) {name}{marker_str}")

    # Pre-select a default only when detection is unambiguous (exactly one).
    default_name = detected[0] if len(detected) == 1 else None
    default_idx = names.index(default_name) + 1 if default_name else None
    while True:
        raw = ask(
            f"Provider [1-{len(names)}]",
            default=str(default_idx) if default_idx else None,
            show_default=bool(default_idx),
        )
        if raw in names:
            return raw
        try:
            idx = int(raw)
            if 1 <= idx <= len(names):
                return names[idx - 1]
        except ValueError:
            pass
        console.print(f"[red]Invalid choice[/]: {raw!r}. Enter 1..{len(names)} or a provider name.")


def _wizard_harness_prompt(current_channel: str | None = None) -> str:
    """Interactive numbered menu for harness channel selection (stable, edge, local)."""
    channels = ["stable", "edge", "local"]
    default_ch = current_channel or "stable"
    default_idx = channels.index(default_ch) + 1 if default_ch in channels else 1

    console.print("[bold]Choose harness channel:[/]")
    for idx, ch in enumerate(channels, start=1):
        marker = " [dim](current)[/]" if ch == current_channel else ""
        console.print(f"  {idx}) {ch}{marker}")

    while True:
        raw = click.prompt(
            f"Harness channel [1-{len(channels)}]",
            default=str(default_idx),
            show_default=True,
        )
        if raw in channels:
            return raw
        try:
            idx = int(raw)
            if 1 <= idx <= len(channels):
                return channels[idx - 1]
        except ValueError:
            pass
        console.print(f"[red]Invalid choice[/]: {raw!r}. Enter 1..{len(channels)} or channel name.")


class ClickInitWizard:
    """The terminal answers: stdin says whether anyone is there, click asks the questions."""

    def is_interactive(self) -> bool:
        return _stdin_is_tty()

    def detected_providers(self) -> list[Surface]:
        from ..surface_registry import get_surface

        return [get_surface(name) for name in _detected_providers()]

    def choose_provider(self, detected: list[Surface]) -> Surface:
        from ..surface_registry import get_surface

        return get_surface(_wizard_provider_prompt([s.name for s in detected]))

    def choose_channel(self, current: Channel | None) -> Channel:
        return Channel(_wizard_harness_prompt(None if current is None else current.value))


class AssemblerBootstrapper:
    """One ``Assembler`` for the whole run, built before the pipeline starts."""

    def __init__(self, project_dir: Path) -> None:
        try:
            self._asm = _assembler(project_dir)
        except Exception as exc:  # noqa: BLE001 — any load failure refuses; the silent branch reset the provider
            raise InitConfigUnreadableError(repr(exc)) from exc

    @property
    def config(self) -> ProjectConfig:
        return self._asm.project_config

    def init(
        self,
        *,
        provider: str,
        role: str | None,
        task_prefix: str | None,
        ai_hats_dir: Path | None,
        venv_path: Path | None,
        manage_gitignore: bool | None,
        channel: Channel | None,
        harness_path: Path | None,
    ) -> None:
        self._asm.init(
            provider=provider,
            role=role,
            task_prefix=task_prefix,
            ai_hats_dir=None if ai_hats_dir is None else str(ai_hats_dir),
            venv_path=None if venv_path is None else str(venv_path),
            manage_gitignore=manage_gitignore,
            channel=None if channel is None else channel.value,
            harness_path=None if harness_path is None else str(harness_path),
        )

    def verify_runtime_hooks(self, *, backup_path: Path | None) -> None:
        from ..assembler import AssemblyError
        from ..migration_assert import assert_runtime_hooks_resolve

        try:
            assert_runtime_hooks_resolve(self._asm.project_dir, backup_path=backup_path)
        except AssemblyError as exc:
            raise InitRefusedError(f"[red]Init refused[/]:\n{exc}") from exc

    def report_diagnostics(self) -> None:
        self._asm._run_diagnostics()


def _launch_wizard_session(cmd: list[str]) -> None:
    """Replace the current process with the command prepared by `PrepareExecuteSessionStep`.

    Uses ``os.execvp`` so the interactive provider CLI takes over the
    terminal cleanly — same handoff pattern as ``exec_claude_with_retro``.
    """
    console.print("[cyan]→ Launching initial-wizard session …[/]")
    os.execvp(cmd[0], cmd)  # noqa: S606


def _build_init_pipeline_params(
    project_dir: Path,
    wizard: ClickInitWizard,
    bootstrapper: AssemblerBootstrapper,
    provider: str | None,
    role: str | None,
    task_prefix: str | None,
    ai_hats_dir: str | None,
    venv_path: str | None,
    no_manage_gitignore: bool,
    no_wizard: bool,
    channel: str | None,
    harness_path: str | None,
) -> InitRunParams:
    """Map CLI options into the init pipeline's params."""
    return InitRunParams(
        project_dir=project_dir,
        wizard=wizard,
        bootstrapper=bootstrapper,
        provider=provider,
        role=role,
        task_prefix=task_prefix,
        ai_hats_dir=None if ai_hats_dir is None else Path(ai_hats_dir),
        venv_path=None if venv_path is None else Path(venv_path),
        no_manage_gitignore=no_manage_gitignore,
        no_wizard=no_wizard,
        channel=None if channel is None else Channel(channel),
        harness_path=None if harness_path is None else Path(harness_path),
    )


@click.command()
@click.option("--provider", "-p", default=None, help="Provider (see `ai-hats list providers`)")
@click.option("--role", "-r", default=None, help="Role to apply after init")
@click.option(
    "--task-prefix",
    "task_prefix",
    default=None,
    help="Task-id prefix for `rack create` (e.g. ACME). "
    "Default: HATS. Set it explicitly — auto-detection from existing task "
    "folders went with the removed `ai-hats task` CLI.",
)
@click.option(
    "--ai-hats-dir",
    "ai_hats_dir",
    default=None,
    help="Custom framework directory (default: .agent/ai-hats). "
    "Cannot be changed after first init without manual relocation.",
)
@click.option(
    "--venv",
    "venv_path",
    default=None,
    help="Point ai-hats at an existing venv instead of the managed "
    "default <ai-hats-dir>/.venv. Path can be relative or absolute.",
)
@click.option(
    "--no-manage-gitignore",
    "no_manage_gitignore",
    is_flag=True,
    default=False,
    help="Do not auto-add ai-hats entries to .gitignore.",
)
@click.option(
    "--no-wizard",
    is_flag=True,
    default=False,
    help="Skip the interactive wizard (CI / scripted mode).",
)
@click.option(
    "--no-update",
    is_flag=True,
    default=False,
    help="Deprecated no-op, still accepted: `self init` never runs "
    "`self update` — run `ai-hats self update` explicitly.",
)
@click.option(
    "--channel",
    "channel",
    type=click.Choice(["local", "edge", "stable"]),
    default=None,
    help="Harness source channel: overrides the auto-default "
    "(local when the host ai-hats is an editable dev clone, else stable).",
)
@click.option(
    "--harness-path",
    "harness_path",
    default=None,
    help="Local-only: editable source path for --channel local "
    "(default: detected editable source, else project root).",
)
def init(
    provider: str | None,
    role: str | None,
    task_prefix: str | None,
    ai_hats_dir: str | None,
    venv_path: str | None,
    no_manage_gitignore: bool,
    no_wizard: bool,
    no_update: bool,
    channel: str | None,
    harness_path: str | None,
):
    """Initialize ai-hats in the current directory.

    Default (TTY, no -p/-r flags) → launches an interactive wizard:
    asks for provider (smart default by ~/.<provider> presence), writes a
    minimal ai-hats.yaml, then hands off to the `initial-wizard` role
    session for stack-detection, role selection, customization and
    feedback-policy setup.

    Flag-only path (both --provider and --role provided, or --no-wizard,
    or non-TTY stdin) preserves the original non-interactive behavior
    for CI and scripted invocations.
    """
    # init anchors HERE when nothing resolves: a bare directory has no markers,
    # and the silent cwd fallback lives nowhere else any more.
    try:
        project_dir = resolve_project(writes=True).layout.root
    except ProjectNotFoundError:
        project_dir = Path.cwd()
    except ProjectConfigError as exc:  # a re-init on an unreadable yaml refuses, never resets
        raise InitConfigUnreadableError(str(exc)) from exc

    # Mirror the `config --channel` guard — a path only means the
    # local channel.
    if harness_path is not None and channel != "local":
        console.print("[red]Error[/]: --harness-path is only valid with --channel local.")
        raise SystemExit(2)

    # Wizard choice moved into the pipeline — no local branch here.
    from ..pipeline import run_pipeline
    from ..pipeline_catalog import INIT

    init_params = _build_init_pipeline_params(
        project_dir=project_dir,
        wizard=ClickInitWizard(),
        bootstrapper=AssemblerBootstrapper(project_dir),
        provider=provider,
        role=role,
        task_prefix=task_prefix,
        ai_hats_dir=ai_hats_dir,
        venv_path=venv_path,
        no_manage_gitignore=no_manage_gitignore,
        no_wizard=no_wizard,
        channel=channel,
        harness_path=harness_path,
    )

    already = (project_dir / PROJECT_CONFIG).exists()
    agent_dir = project_dir / ".agent"
    agent_existed_before = agent_dir.exists()

    try:
        result = run_pipeline(INIT, init_params)
    except BaseException:
        if (
            not already
            and not agent_existed_before
            and agent_dir.exists()
            and not (project_dir / PROJECT_CONFIG).exists()
        ):
            shutil.rmtree(agent_dir, ignore_errors=True)  # safe-delete: ok init-cleanup
        raise

    outcome = InitOutcome.of(result)
    for line in outcome.notices:
        console.print(line)
    if outcome.execute_cmd:
        _launch_wizard_session(outcome.execute_cmd)


# `self sync-hooks` removed — hook drift healing is session-start only.


@click.command("set")
@click.option("--provider", "-p", default=None, help="Provider (see `ai-hats list providers`)")
@click.option("--role", "-r", default=None, help="Role to apply")
@click.option(
    "--task-prefix",
    "task_prefix",
    default=None,
    help="Task-id prefix for `rack create` (e.g. ACME). Overwrites existing.",
)
@click.option(
    "--venv",
    "venv_path",
    default=None,
    help="Point ai-hats at an existing venv (relative or absolute path). "
    "Pair with --no-venv to reset to the managed default.",
)
@click.option(
    "--no-venv",
    "no_venv",
    is_flag=True,
    default=False,
    help="Reset venv_path to the managed default (<ai_hats_dir>/.venv).",
)
@click.option(
    "--manage-gitignore/--no-manage-gitignore",
    "manage_gitignore",
    default=None,
    help="Toggle whether ai-hats auto-manages the project .gitignore entry.",
)
@click.option(
    "--ai-hats-dir",
    "ai_hats_dir",
    default=None,
    help="Relocate the framework directory. Moves library/, tracker/, "
    "sessions/, STATE.md to the new path; updates yaml and .gitignore; "
    "deletes managed venv (recreated on next session).",
)
@click.option(
    "--channel",
    "channel",
    type=click.Choice(["local", "edge", "stable"]),
    default=None,
    help="Harness source channel: local (editable working tree), "
    "edge (repo HEAD), stable (latest PyPI release). Pure yaml, like --venv.",
)
@click.option(
    "--repo",
    "repo",
    default=None,
    help="Edge-only: override the upstream repo URL the edge channel installs from.",
)
@click.option(
    "--path",
    "harness_path",
    default=None,
    help="Local-only: editable source path for the local channel "
    "(default: detected editable source, else project root; a dir whose pyproject "
    "does not name ai-hats makes `self update` heal from edge and name this flag).",
)
def set_role(
    provider: str | None,
    role: str | None,
    task_prefix: str | None,
    venv_path: str | None,
    no_venv: bool,
    manage_gitignore: bool | None,
    ai_hats_dir: str | None,
    channel: str | None,
    repo: str | None,
    harness_path: str | None,
):
    """Configure project: provider, role, prefix, venv, gitignore, framework dir, channel."""
    from ..models import ProjectConfig

    if venv_path is not None and no_venv:
        console.print("[red]Conflict[/]: pass either --venv PATH or --no-venv, not both.")
        raise SystemExit(1)

    any_change = (
        provider
        or role
        or task_prefix is not None
        or venv_path is not None
        or no_venv
        or manage_gitignore is not None
        or ai_hats_dir is not None
        or channel is not None
        or repo is not None
        or harness_path is not None
    )
    if not any_change:
        console.print(
            "[red]Specify at least one of[/]: --provider/-p, --role/-r, "
            "--task-prefix, --venv/--no-venv, --manage-gitignore/--no-manage-gitignore, "
            "--ai-hats-dir, --channel/--repo/--path."
        )
        raise SystemExit(1)

    # Auto-init anchors at cwd when nothing resolves — same form as init.
    try:
        project_dir = resolve_project(writes=True).layout.root
    except ProjectNotFoundError:
        project_dir = Path.cwd()
    asm = _assembler(project_dir)

    # Auto-init if project not yet initialized
    if not (project_dir / PROJECT_CONFIG).exists():
        try:
            asm.init(provider=provider, task_prefix=task_prefix)
        except ValueError as err:
            console.print(f"[red]Error[/]: {err}")
            raise SystemExit(1)
        console.print(f"[green]Initialized[/] ai-hats in {project_dir}")
    elif provider and not role:
        try:
            asm.set_default_provider(provider)
        except ValueError as err:
            console.print(f"[red]Error[/]: {err}")
            raise SystemExit(1)

    # task-prefix is set independently of role/provider, and overwrites
    # any existing value (unlike `self init` which refuses conflicts).
    if task_prefix is not None and (project_dir / PROJECT_CONFIG).exists():
        try:
            validated = ProjectConfig.validate_task_prefix(task_prefix)
        except ValueError as err:
            console.print(f"[red]Error[/]: {err}")
            raise SystemExit(1)
        asm.save_config(task_prefix=validated)
        console.print(f"[green]Task prefix set[/]: [bold]{validated}[/]")

    # --venv / --no-venv — pure yaml field (ai-hats.yaml on schema 4, local.yaml on schema 5).
    if venv_path is not None or no_venv:
        from ..paths import normalize_venv_path

        new_venv: str | None = None
        if venv_path is not None:
            try:
                new_venv = normalize_venv_path(venv_path)
            except ValueError as err:
                console.print(f"[red]Error[/]: {err}")
                raise SystemExit(1)
        # else: --no-venv → keep new_venv as None
        if asm.project_config.schema_version >= 5:
            from ..processing.slots import machine_venv, write_local_venv

            local_path = asm.layout.base / "local.yaml"
            if machine_venv(local_path) == new_venv:
                console.print("[dim]venv unchanged[/]")
            else:
                write_local_venv(local_path, new_venv)
                label = new_venv if new_venv is not None else "managed (default)"
                console.print(f"[green]Updated[/]: venv = [bold]{label}[/] ({local_path})")
        elif asm.project_config.venv_path == new_venv:
            console.print("[dim]venv_path unchanged[/]")
        else:
            asm.save_config(venv_path=new_venv)
            label = new_venv if new_venv is not None else "managed (default)"
            console.print(f"[green]Updated[/]: venv_path = [bold]{label}[/]")

    # --channel / --repo / --path — harness source. Mirrors --venv:
    # pure yaml, no filesystem state. The initial-wizard applies the channel via
    # this flag — it never edits ai-hats.yaml directly.
    if channel is not None or repo is not None or harness_path is not None:
        from ..models import Channel, HarnessConfig

        current = asm.project_config.harness
        if channel is not None:
            # An explicit channel resets repo/path to only what is passed now, so
            # switching away from edge/local never carries a stale repo/path.
            new_channel = Channel(channel)
            new_repo, new_path = repo, harness_path
        else:
            new_channel = current.channel
            new_repo = repo if repo is not None else current.repo
            new_path = harness_path if harness_path is not None else current.path
        if new_repo is not None and new_channel is not Channel.EDGE:
            console.print("[red]Error[/]: --repo is only valid with --channel edge.")
            raise SystemExit(1)
        if new_path is not None and new_channel is not Channel.LOCAL:
            console.print("[red]Error[/]: --path is only valid with --channel local.")
            raise SystemExit(1)
        new_harness = HarnessConfig(channel=new_channel, repo=new_repo, path=new_path)
        if current == new_harness:
            console.print("[dim]harness unchanged[/]")
        else:
            asm.save_config(harness=new_harness)
            console.print(f"[green]Updated[/]: channel = [bold]{new_channel.value}[/]")

    # --manage-gitignore / --no-manage-gitignore — pure yaml toggle.
    if manage_gitignore is not None:
        if asm.project_config.manage_gitignore == manage_gitignore:
            console.print("[dim]manage_gitignore unchanged[/]")
        else:
            asm.save_config(manage_gitignore=manage_gitignore)
            console.print(f"[green]Updated[/]: manage_gitignore = [bold]{manage_gitignore}[/]")

    # --ai-hats-dir — relocate framework directory (heavy operation).
    if ai_hats_dir is not None:
        try:
            reloc = asm.relocate(ai_hats_dir)
        except ValueError as err:
            console.print(f"[red]Error[/]: {err}")
            raise SystemExit(1)
        if not reloc.changed:
            console.print("[dim]ai_hats_dir unchanged[/]")
        else:
            console.print(
                f"[green]Relocated[/]: ai_hats_dir = [bold]{reloc.new}[/] (was {reloc.old})"
            )
            if reloc.moved:
                console.print(f"  moved: {', '.join(reloc.moved)}")
            if reloc.venv_removed:
                console.print(
                    "  [yellow]managed venv removed[/] — will be recreated on next session"
                )
            if reloc.gitignore_updated:
                console.print("  .gitignore entry updated")
            elif not asm.project_config.manage_gitignore:
                console.print(
                    "  [yellow]warning[/]: .gitignore not auto-managed — update it manually"
                )

    if role:
        # Yaml-only update — composition validates but does not
        # materialize. ``active_role`` stays untouched (it's a runtime
        # cache, written by ``runtime._launch_session`` at session start).
        try:
            result = asm.set_default_role(role, provider_name=provider)
        except ValueError as err:
            console.print(f"[red]Error[/]: {err}")
            raise SystemExit(1)
        if result.errors:
            for err in result.errors:
                console.print(f"  [yellow]Warning[/]: {err}")
        console.print(f"[green]Default role[/]: [bold]{result.name}[/] ({asm.config_path})")
        console.print(f"  Rules: {len(result.rules)}")
        console.print(f"  Skills: {len(result.skills)}")
        console.print(f"  Injections: {len(result.injections)}")
        console.print(
            "  [dim]💡 Composed per-session. A direct provider session reads no "
            "ai-hats content — use `ai-hats execute` for role + user-rules.[/]"
        )

    console.print(f"  Provider: [bold]{provider or asm.project_config.provider}[/]")


def _apply_overlay_edits(
    overlay,
    *,
    add_trait: tuple,
    remove_trait: tuple,
    add_rule: tuple,
    remove_rule: tuple,
    add_skill: tuple,
    remove_skill: tuple,
    injection_append: str | None,
) -> None:
    """In-place edit of ``OverlayConfig`` from CLI flags.

    Convention: opposite-side undo (e.g., adding a trait that was previously
    in ``remove_traits`` removes it from there) makes typo correction one
    command. To express a deliberate reorder ("move X to the layer's tail"),
    edit the yaml file directly so that both ``add: [X]`` and ``remove: [X]``
    coexist in the same overlay — composer's sequential apply honours this.
    """
    for t in add_trait:
        if t not in overlay.add_traits:
            overlay.add_traits.append(t)
        if t in overlay.remove_traits:
            overlay.remove_traits.remove(t)
    for t in remove_trait:
        if t not in overlay.remove_traits:
            overlay.remove_traits.append(t)
        if t in overlay.add_traits:
            overlay.add_traits.remove(t)
    for r in add_rule:
        if r not in overlay.add_rules:
            overlay.add_rules.append(r)
        if r in overlay.remove_rules:
            overlay.remove_rules.remove(r)
    for r in remove_rule:
        if r not in overlay.remove_rules:
            overlay.remove_rules.append(r)
        if r in overlay.add_rules:
            overlay.add_rules.remove(r)
    for s in add_skill:
        if s not in overlay.add_skills:
            overlay.add_skills.append(s)
        if s in overlay.remove_skills:
            overlay.remove_skills.remove(s)
    for s in remove_skill:
        if s not in overlay.remove_skills:
            overlay.remove_skills.append(s)
        if s in overlay.add_skills:
            overlay.add_skills.remove(s)
    if injection_append is not None:
        overlay.injection_append = injection_append


def _print_overlay(layer_label: str, role: str, overlay) -> None:
    """Render an overlay for ``--show`` output, with a layer banner."""
    import yaml as _yaml

    if overlay.is_empty:
        console.print(f"[dim]No {layer_label} customizations for {role}[/]")
        return
    console.print(f"[bold]{role}[/] ({layer_label}) customizations:")
    console.print(_yaml.dump(overlay.to_dict(), default_flow_style=False).rstrip())


@click.command()
@click.argument("role")
@click.option("--add-trait", multiple=True, help="Add a trait to the role")
@click.option("--remove-trait", multiple=True, help="Remove a trait from the role")
@click.option("--add-rule", multiple=True, help="Add a rule to the role")
@click.option("--remove-rule", multiple=True, help="Remove a rule from the role")
@click.option("--add-skill", multiple=True, help="Add a skill to the role")
@click.option("--remove-skill", multiple=True, help="Remove a skill from the role")
@click.option("--injection-append", default=None, help="Append injection text")
@click.option("--show", "show_only", is_flag=True, help="Show current customizations")
@click.option("--reset", "do_reset", is_flag=True, help="Remove all customizations for role")
@click.option(
    "--global",
    "is_global",
    is_flag=True,
    help="Target the user-level customizations (~/.ai-hats/customizations.yaml) "
    "instead of the project. Symmetric in syntax; writes go to your home so they "
    "apply to every project you open.",
)
@click.option(
    "--project",
    "is_project",
    is_flag=True,
    help="Target the project layer explicitly (default; mutually exclusive with --global).",
)
def customize(
    role: str,
    add_trait: tuple,
    remove_trait: tuple,
    add_rule: tuple,
    remove_rule: tuple,
    add_skill: tuple,
    remove_skill: tuple,
    injection_append: str | None,
    show_only: bool,
    do_reset: bool,
    is_global: bool,
    is_project: bool,
):
    """Customize a role — add/remove traits, rules, skills (project or user-level).

    Two layers, symmetric syntax:

    \b
      ai-hats config customize <role> --add-trait T            # project (default)
      ai-hats config customize <role> --add-trait T --global   # user-wide

    Inspection:

    \b
      ai-hats config customize <role> --show                   # both layers
      ai-hats config customize <role> --show --global          # only global
      ai-hats config customize <role> --show --project         # only project

    Reset:

    \b
      ai-hats config customize <role> --reset                  # clear project
      ai-hats config customize <role> --reset --global         # clear global

    Compose order is built-in → global → project, so project edits override
    user-wide defaults for the current project.
    """
    from ..models import OverlayConfig, ProjectConfig, UserConfig
    from ..role_spec import has_operators

    if role and has_operators(role):
        raise click.BadParameter(
            "runtime composition ('+' / '-') cannot be persisted.\n"
            "Use: ai-hats config customize <role> --add-trait <name>"
        )

    if is_global and is_project:
        raise click.UsageError("--global and --project are mutually exclusive")

    # The global layer works OUTSIDE a project; only the project layer needs one.
    try:
        project_path = resolve_project(writes=True).layout.root / PROJECT_CONFIG
    except ProjectNotFoundError:
        project_path = None
    user_path = UserConfig.default_path()

    if is_global:
        from ..paths._dirs import user_home

        user_root = user_home() / ".ai-hats"
        if (user_root / "config.yaml").is_file() or (user_root / "library").is_dir():
            console.print(
                "[red]Error[/]: user config is migrated to flat library — "
                f"manage overrides as files under {user_root / 'library' / 'overrides'} "
                "instead of 'config customize'."
            )
            raise SystemExit(2)
    elif project_path is not None and project_path.exists():
        proj_check = ProjectConfig.from_yaml(project_path)
        if proj_check.schema_version >= 5:
            console.print(
                "[red]Error[/]: schema 5 project uses flat override files — "
                f"manage overrides under {project_path.parent / 'libraries' / 'overrides'} "
                "instead of 'config customize'."
            )
            raise SystemExit(2)

    # ----- SHOW mode -----
    if show_only:
        # `--show` alone shows BOTH layers so the user can see what's at play.
        # `--show --global` / `--show --project` narrow to a single layer.
        if is_global:
            user_cfg = UserConfig.from_yaml(user_path)
            _print_overlay("global", role, user_cfg.customizations.get(role, OverlayConfig()))
            return
        if is_project:
            if project_path is None or not project_path.exists():
                console.print("[red]No ai-hats.yaml found[/].")
                raise SystemExit(1)
            proj_cfg = ProjectConfig.from_yaml(project_path)
            _print_overlay("project", role, proj_cfg.customizations.get(role, OverlayConfig()))
            return
        # No layer flag → render both.
        user_cfg = UserConfig.from_yaml(user_path)
        _print_overlay("global", role, user_cfg.customizations.get(role, OverlayConfig()))
        if project_path is not None and project_path.exists():
            proj_cfg = ProjectConfig.from_yaml(project_path)
            _print_overlay("project", role, proj_cfg.customizations.get(role, OverlayConfig()))
        else:
            console.print("[dim]No project ai-hats.yaml — only the global layer is in effect.[/]")
        return

    # ----- RESET mode -----
    if do_reset:
        if is_global:
            with _config_lock(user_path):
                user_cfg = UserConfig.from_yaml(user_path)
                user_cfg.customizations.pop(role, None)
                user_cfg.save(user_path)
            console.print(
                f"[green]Reset[/] (global) customizations for [bold]{role}[/] ([dim]{user_path}[/])"
            )
            return
        if project_path is None or not project_path.exists():
            console.print("[red]No ai-hats.yaml found[/].")
            raise SystemExit(1)
        with _config_lock(project_path):
            proj_cfg = ProjectConfig.from_yaml(project_path)
            proj_cfg.customizations.pop(role, None)
            proj_cfg.save(project_path)
        console.print(f"[green]Reset[/] (project) customizations for [bold]{role}[/]")
        return

    # ----- WRITE mode -----
    has_changes = any(
        [add_trait, remove_trait, add_rule, remove_rule, add_skill, remove_skill, injection_append]
    )
    if not has_changes:
        console.print("[yellow]No changes specified[/]. Use --add-trait, --remove-trait, etc.")
        return

    if is_global:
        with _config_lock(user_path):
            user_cfg = UserConfig.from_yaml(user_path)
            overlay = user_cfg.customizations.get(role, OverlayConfig())
            _apply_overlay_edits(
                overlay,
                add_trait=add_trait,
                remove_trait=remove_trait,
                add_rule=add_rule,
                remove_rule=remove_rule,
                add_skill=add_skill,
                remove_skill=remove_skill,
                injection_append=injection_append,
            )
            user_cfg.customizations[role] = overlay
            user_cfg.save(user_path)
        console.print(
            f"[green]Updated[/] (global) customizations for [bold]{role}[/] ([dim]{user_path}[/])"
        )
        _print_overlay("global", role, overlay)
        return

    # Default: project layer.
    if project_path is None or not project_path.exists():
        console.print(
            "[red]No ai-hats.yaml found[/]. Run: ai-hats config set -r <role> -p <provider>"
        )
        raise SystemExit(1)
    with _config_lock(project_path):
        proj_cfg = ProjectConfig.from_yaml(project_path)
        overlay = proj_cfg.customizations.get(role, OverlayConfig())
        _apply_overlay_edits(
            overlay,
            add_trait=add_trait,
            remove_trait=remove_trait,
            add_rule=add_rule,
            remove_rule=remove_rule,
            add_skill=add_skill,
            remove_skill=remove_skill,
            injection_append=injection_append,
        )
        proj_cfg.customizations[role] = overlay
        proj_cfg.save(project_path)
    console.print(f"[green]Updated[/] (project) customizations for [bold]{role}[/]")
    _print_overlay("project", role, overlay)


@click.command()
def status():
    """Show current role, dependency tree, and health."""
    # Two questions, two sources: the tree answers "what am I
    # editing" and follows cwd; Health answers "what is installed in this
    # project" and stays project-keyed.
    asm = _assembler(resolve_project_lenient().layout.root, prefer_cwd=True)
    st = asm.status()

    # The role + tree section is role-dependent, but install
    # diagnostics in the Health section below are useful regardless of
    # whether a role is composed (e.g. answering "what version am I
    # running, where does it live" before init). Don't early-return on
    # missing role — fall through to the Health block.
    if not st["role"]:
        console.print("[yellow]No role active[/]")
    else:
        console.print(f"Role: [bold]{st['role']}[/]")
        console.print(f"Provider: {st['provider']}")

    # Harness channel — a config-side read (NOT _gather_install_info,
    # which is install-level with no config access). The full install-Source
    # line redesign is deferred; this is the minimal config view.
    from ..models import Channel

    channel = asm.project_config.harness.channel
    _hint = {
        Channel.LOCAL: "editable working tree",
        Channel.EDGE: "repo HEAD",
        Channel.STABLE: "latest PyPI release",
    }[channel]
    console.print(f"Channel: [bold]{channel.value}[/]  [dim]({_hint})[/]")

    # Dependency tree (each node tagged with source layer).
    if st["role"] and st["tree"]:
        provenance = st["tree"].get("provenance", {})

        def _tag(component_type: str, name: str) -> str:
            """Return a source-tag suffix like ``  (global)`` for a node.

            Defaults to ``built-in`` when no overlay claims the name.
            Empty for ``priorities`` (no layer notion).
            """
            label = provenance.get(component_type, {}).get(name, "built-in")
            color = {"global": "magenta", "project": "cyan"}.get(label, "dim")
            return f"  [{color}]({label})[/{color}]"

        tree = Tree(f"[bold]{st['tree']['name']}[/]")
        if st["tree"]["priorities"]:
            p_branch = tree.add("[dim]priorities[/]")
            for p in st["tree"]["priorities"]:
                p_branch.add(p)
        if st["tree"].get("traits"):
            t_branch = tree.add("[dim]traits[/]")
            for t in st["tree"]["traits"]:
                t_branch.add(f"{t}{_tag('traits', t)}")
        if st["tree"]["rules"]:
            r_branch = tree.add("[dim]rules[/]")
            for r in st["tree"]["rules"]:
                r_branch.add(f"{r}{_tag('rules', r)}")
        if st["tree"]["skills"]:
            s_branch = tree.add("[dim]skills[/]")
            for s in st["tree"]["skills"]:
                s_branch.add(f"{s}{_tag('skills', s)}")
        console.print(tree)
        console.print(
            "[dim]Legend:[/] [dim](built-in)[/]  [magenta](global)[/]  [cyan](project)[/]"
        )

    # Health — prefixed with install-level diagnostics (version,
    # interpreter, venv, source, library, resolved-via, repo HEAD) so a
    # single ``config status`` answers both project-config and "where does
    # my ai-hats live" questions. The project-side check (system_prompt)
    # prints after, with its OK/Missing icon.
    from .maintenance import _gather_install_info

    from ..assembler import HealthStatus

    console.print("\n[bold]Health:[/]")
    for key, val in _gather_install_info().items():
        console.print(f"  {key}: [dim]{val}[/]", highlight=False)
    if st.get("health"):
        for component, status_val in st["health"].items():
            icon = "[green]OK[/]" if status_val == HealthStatus.OK else "[red]Missing[/]"
            console.print(f"  {component}: {icon}", highlight=False)

    # Stray-shadow detector. WARN (never delete) if any ai-hats on
    # PATH lives outside the sanctioned host launcher — these shadow it and may
    # run stale/mis-resolved. In-band visibility for the same scan bootstrap.sh
    # --repair does out-of-band.
    from .maintenance import _stray_shadow_warning, find_stray_launchers

    strays = find_stray_launchers()
    if strays:
        console.print(f"\n[bold yellow]{_stray_shadow_warning(strays)}[/]", highlight=False)

    if st.get("errors"):
        console.print("\n[bold yellow]Errors:[/]")
        for err in st["errors"]:
            console.print(f"  [yellow]{err}[/]")


@click.command("show-prompt")
@click.option(
    "--role",
    "-r",
    default=None,
    help="Role to materialize (default: active_role from ai-hats.yaml).",
)
@click.option(
    "--provider",
    "-p",
    default=None,
    help="Provider for build_system_prompt formatting (default: configured).",
)
@click.option(
    "--stats",
    is_flag=True,
    help="Emit composition_stats JSON to stdout instead of the prompt text.",
)
def show_prompt(role: str | None, provider: str | None, stats: bool):
    """Print the system prompt the agent would see for ROLE.

    Pure read — composes the role and renders through the provider's
    build_system_prompt, no session/file/spawn. Runs through the same
    ``materialize_system_prompt`` pipeline step that future runtime
    consumers will share.

    Examples
    --------

    \b
    ai-hats config show-prompt                    # active role, text
    ai-hats config show-prompt --role architect   # any role
    ai-hats config show-prompt --stats            # structured JSON
    ai-hats config show-prompt | grep "E2E gate"  # marker presence
    """
    from ..composition_seam import build_preview_payload
    from ._entry import resolve_project as _resolve_project

    project_dir = _resolve_project().layout.root
    pipeline = preview_pipeline(stats=stats)
    from ..diagnostics import emit_to_stderr

    try:
        # Compose at the seam, seed the payload into the pipeline.
        payload = build_preview_payload(project_dir, role=role, provider=provider)
        emit_to_stderr(payload.diagnostics)
        pipeline.run(composition=payload)
    except RuntimeError as e:
        console.print(f"[red]{e}[/red]")
        sys.exit(2)


def preview_pipeline(*, stats: bool):
    """The two steps that print a preview payload — one printer for
    ``config show-prompt`` and ``-re show-prompt`` alike.

    Built in-process, the same shape as ``core/pipelines/preview.yaml`` (shipped
    as the canonical reference): the YAML loader resolves pipelines through the
    installed package's bundled library and is opaque to the project's
    ``library_paths``, so the programmatic build keeps the CLI runnable from any
    project layout.
    """
    from ..pipeline.pipeline import build as build_pipeline
    from ..pipeline.steps.emit import EmitStdout
    from ..pipeline.steps.materialize import MaterializeSystemPrompt

    emit_key = "composition_stats" if stats else "system_prompt_text"
    emit_fmt = "json" if stats else "text"
    return build_pipeline(
        MaterializeSystemPrompt(),
        EmitStdout({"key": emit_key, "format": emit_fmt}),
        name="preview",
    )


def do_bump(*, migrate_force: bool, check_branches: bool) -> int:
    """Run the bump pipeline in-process. Returns process exit code.

    ``bump`` is no longer exposed as
    ``ai-hats self bump`` — it's an internal operation reachable only
    via :mod:`ai_hats._bump_internal` (fresh-subprocess path used by
    ``self update``) or via ``self init`` after the in-process
    assembler hook.

    ``Assembler.bump`` was replaced by ``_refresh`` — the
    bump pipeline is now an explicit composition here:

    1. ``_run_v07_migration`` — v0.6 → v0.7 layout heal (CLI-kwarg-gated,
       kept outside ``_refresh`` to preserve a clean signature).
    2. ``_refresh(install_time=True)`` — registry replay + scaffold +
       canonical + hooks.
    3. ``_run_diagnostics`` — orphan warning + empty .agent/ note
       (user-initiated path).

    Safe-to-delete v0.6 files are swept transparently; user-edited
    files refuse with per-file guidance. ``migrate_force`` bypasses
    the refusal (one stderr WARN per file). ``check_branches`` warns
    when local branches modify paths slated for deletion. No
    auto-commit — review with ``git status`` and commit at leisure.
    """
    from ..assembler import AssemblyError
    from ..materialize import compose_to_heal
    from ..migration_assert import assert_runtime_hooks_resolve
    from ..migration_backup import BackupError, snapshot_pre_bump

    asm = _assembler(resolve_project_lenient(writes=True).layout.root)
    backup_path = None
    try:
        # 0. Pre-bump snapshot BEFORE any destructive step.
        # _run_v07_migration / registry healer / _migrate_layout_v4 all
        # mutate the project tree; the tarball under /tmp is the
        # always-on recovery handle. Hard-fail on BackupError —
        # proceeding without a snapshot defeats the safety guarantee.
        try:
            backup_path = snapshot_pre_bump(asm.project_dir, label="bump")
        except BackupError as be:
            console.print(f"[red]Pre-bump backup failed[/]: {be}")
            return 1

        # 1. v0.6→v0.7 layout heal — must run BEFORE registry (step 6
        # = _migrate_layout_v4 expects v0.7 tree).
        asm._run_v07_migration(force=migrate_force, check_branches=check_branches)

        # 2. Compose for the active role (or None if none set). Passed
        # through to _refresh which installs role git hooks.
        cfg = asm.project_config
        role_name = cfg.active_role or cfg.default_role
        result = compose_to_heal(asm, role_name) if role_name else None

        # 3. Unified heal/install.
        asm._refresh(install_time=True, result=result)

        # 4. Diagnostics — user-initiated path; expects state report.
        asm._run_diagnostics()

        # 5. End-of-bump smoke-assert. Every hook
        # command path in .claude/settings.json{,.local} must resolve
        # to an existing file — otherwise Claude Code prints
        # "No such file or directory" on every matching tool call.
        # The error message carries the pre-bump backup path so the
        # user has a one-liner recovery handle.
        assert_runtime_hooks_resolve(asm.project_dir, backup_path=backup_path)
    except AssemblyError as e:
        # Render the user-edits refusal message via Rich so the
        # per-file guidance markup (`[bold]…[/]`, `[yellow]…[/]`) inside
        # ``render_user_edits_refusal`` displays cleanly. ``console.print``
        # auto-renders newline-separated Rich markup.
        console.print(f"[red]Bump refused[/]:\n{e}")
        return 1
    if result is None:
        console.print("[green]Bumped[/]: migrations + scaffold + canonical refreshed")
    else:
        console.print(f"[green]Bumped[/]: {result.name} (hooks re-installed)")
    console.print(
        "  [dim]💡 A direct provider session reads no ai-hats content. "
        "Run `ai-hats execute [-r ROLE]` for role + user-rules.[/]"
    )
    # Surface the trash-bin banner so the user knows where
    # snapshots from this bump live (if any).
    from ai_hats_core.safe_delete import session_summary as _trash_summary

    banner = _trash_summary()
    if banner:
        console.print(f"  [dim]{banner}[/]")
    return 0
