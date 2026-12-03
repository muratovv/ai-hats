"""`ai-hats list` — inspect components in the flat library."""

from __future__ import annotations

import logging
from pathlib import Path

from ai_hats_core.layout import ProjectLayout

import click

from ._entry import resolve_project
from ._helpers import _assembler, console

logger = logging.getLogger(__name__)


@click.group("list")
def list_cmd():
    """List available components."""
    pass


def _flat_roots():
    from ..composition_seam import _candidate_roots

    project = resolve_project().layout.root
    asm = _assembler(project, prefer_cwd=True)
    _, roots = _candidate_roots(asm, project, [])
    return roots


@list_cmd.command("roles")
def list_roles():
    """List available roles."""
    from rich.table import Table

    from ..processing.catalog import list_role_entries

    entries = list_role_entries(_flat_roots())
    if not entries:
        console.print("[dim]No roles found[/]")
        return

    table = Table(show_header=True, header_style="bold", padding=(0, 1))
    table.add_column("Role", style="cyan", no_wrap=True)
    table.add_column("Traits", justify="right")
    table.add_column("Rules", justify="right")
    table.add_column("Skills", justify="right")
    table.add_column("Priorities", style="dim")

    for entry in entries:
        table.add_row(
            entry.name,
            str(entry.traits_count),
            str(entry.rules_count),
            str(entry.skills_count),
            ", ".join(entry.priorities) if entry.priorities else "",
        )

    console.print(table)


@list_cmd.command("providers")
def list_providers():
    """List available providers."""
    from ..surface_registry import get_surface, surface_names

    for name in sorted(surface_names()):
        provider = get_surface(name)
        sp_path = provider.system_prompt_path(ProjectLayout.at(Path(".")))
        sp_str = str(sp_path) if sp_path is not None else "(session cache)"
        console.print(f"  [cyan]{name}[/]  →  {sp_str}")


@list_cmd.command("traits")
def list_traits():
    """List available traits."""
    from ..processing.catalog import list_traits as flat_traits

    for name in flat_traits(_flat_roots()):
        console.print(f"  [cyan]{name}[/]")


@list_cmd.command("rules")
def list_rules():
    """List available rules."""
    from ..processing.catalog import list_rules as flat_rules

    for name in flat_rules(_flat_roots()):
        console.print(f"  [cyan]{name}[/]")


@list_cmd.command("skills")
def list_skills():
    """List available skills."""
    from ..processing.catalog import list_skills as flat_skills

    for name in flat_skills(_flat_roots()):
        console.print(f"  [cyan]{name}[/]")


@list_cmd.command("capabilities")
def list_capabilities():
    """List available surface capabilities."""
    from rich.table import Table

    from ..processing.catalog import list_capabilities as flat_capabilities

    entries = flat_capabilities(_flat_roots())
    if not entries:
        console.print("[dim]No capabilities found[/]")
        return

    table = Table(show_header=True, header_style="bold", padding=(0, 1))
    table.add_column("Capability", style="cyan", no_wrap=True)
    table.add_column("Surface", no_wrap=True)
    table.add_column("Key", no_wrap=True)
    table.add_column("Summary", style="dim")

    for entry in entries:
        table.add_row(entry.name, entry.surface, entry.key, entry.summary)

    console.print(table)


@list_cmd.command("hooks")
@click.argument("expr")
def list_hooks(expr: str) -> None:
    """Print the hooks a candidate expression arms."""
    from ..composition_seam import build_preview_payload
    from ..diagnostics import emit_to_stderr
    from ..processing import ProcessingError

    try:
        payload = build_preview_payload(resolve_project().layout.root, role=expr)
    except (RuntimeError, ProcessingError) as exc:
        console.print(f"[red]Error[/]: {exc}")
        raise SystemExit(2) from exc
    emit_to_stderr(payload.diagnostics)
    plan = payload.plan
    if plan is None:
        raise click.ClickException("the candidate preview carried no plan")
    for hook in plan.hooks.external:
        click.echo(f"{hook.app}\t{hook.object or '-'}\t{hook.at}\t{hook.declared_by}")
    for hook in plan.hooks.runtime:
        click.echo(f"runtime\t{hook.at.value}\t{hook.matcher}")


@list_cmd.command("overrides")
def list_overrides() -> None:
    """Print the override entities the flat library declares."""
    from ..assembler import Assembler
    from ..composition_seam import _candidate_roots
    from ..processing import read_roots
    from ..processing.parse import entity_type

    project = resolve_project().layout.root
    asm = Assembler(project, prefer_cwd=True)
    _, roots = _candidate_roots(asm, project, [])
    library = read_roots(roots, [])
    names = sorted(
        entity.name
        for layer in library.layers
        for entity in layer.entities
        if entity_type(entity) == "override"
    )
    for name in names:
        click.echo(name)


@list_cmd.command("operations")
def list_operations() -> None:
    """Print the operation entities the flat library declares."""
    from ..assembler import Assembler
    from ..composition_seam import _candidate_roots
    from ..processing import read_roots
    from ..processing.parse import entity_type

    project = resolve_project().layout.root
    asm = Assembler(project, prefer_cwd=True)
    _, roots = _candidate_roots(asm, project, [])
    library = read_roots(roots, [])
    names = sorted(
        entity.name.split("::")[-1]
        for layer in library.layers
        for entity in layer.entities
        if entity_type(entity) == "operation"
    )
    for name in names:
        click.echo(name)


@list_cmd.command("tokens")
@click.argument("name")
@click.option(
    "--approx",
    is_flag=True,
    default=False,
    help="Use len//4 instead of Anthropic SDK",
)
def list_tokens(name: str, approx: bool):
    """Show token cost breakdown for a composite or expression."""
    from rich.table import Table

    from ..composition_seam import build_preview_payload
    from ..costs import analyze_plan
    from ..diagnostics import emit_to_stderr
    from ..processing import ProcessingError

    project_dir = resolve_project().layout.root
    try:
        preview = build_preview_payload(project_dir, role=name)
    except (RuntimeError, ProcessingError) as exc:
        console.print(f"[red]Error[/]: {exc}")
        return
    emit_to_stderr(preview.diagnostics)
    breakdown = analyze_plan(preview.plan, exact=not approx)

    if breakdown.errors:
        for e in breakdown.errors:
            console.print(f"[red]Error[/]: {e}")
        return

    table = Table(title=f"Token costs: {name}", show_footer=True)
    table.add_column("Component", footer="TOTAL", no_wrap=True)
    table.add_column("Category", style="dim")
    table.add_column("Tokens", justify="right", footer=f"{breakdown.total_tokens:,}")
    table.add_column(
        "Always-on", justify="right", footer=f"[bold]{breakdown.always_on_tokens:,}[/]"
    )
    table.add_column("On-demand", justify="right", footer=f"{breakdown.on_demand_tokens:,}")
    table.add_column(
        "Chars",
        justify="right",
        style="dim",
        footer=f"{sum(c.chars for c in breakdown.components):,}",
    )

    for c in breakdown.components:
        table.add_row(
            _display_name(c.name),
            c.category,
            f"{c.tokens:,}",
            f"[bold]{c.always_on_tokens:,}[/]",
            f"{c.on_demand_tokens:,}",
            f"{c.chars:,}",
        )

    console.print(table)
    method = "anthropic SDK" if breakdown.exact else "approx (len//4)"
    console.print(f"[dim]Method: {method}[/]")


def _display_name(member: str) -> str:
    """Short label for a plan member while keeping priorities distinct from body prompts."""
    member = member.removesuffix("::prompt")
    for prefix in ("rules::", "skills::"):
        member = member.removeprefix(prefix)
    return member
