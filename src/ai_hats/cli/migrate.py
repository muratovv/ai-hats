"""CLI entry point for migrating legacy library catalogs and configs to the flat form."""

from __future__ import annotations

import sys
from pathlib import Path

import click


@click.command("migrate")
@click.option(
    "--root",
    type=click.Path(path_type=Path),
    default=None,
    help="Library root to translate (default: active builtin library root).",
)
@click.option(
    "--only",
    multiple=True,
    metavar="COMPOSITE",
    help="Roles or traits whose closure to translate.",
)
@click.option(
    "--home",
    type=click.Path(path_type=Path),
    default=None,
    help="Legacy user (~/.ai-hats) or project directory to translate.",
)
@click.option(
    "--out",
    type=click.Path(path_type=Path),
    default=None,
    help="Target flat library directory for --home.",
)
@click.option(
    "--known",
    type=click.Path(path_type=Path),
    default=None,
    help="Flat root of composites that exist (warns on unknown roles).",
)
@click.option(
    "--carried-away",
    "carried_away",
    type=click.Path(path_type=Path),
    default=None,
    help="Flat root to scan for subtracted composites removing shared members.",
)
@click.option(
    "--cutover",
    is_flag=True,
    help="Replace old catalogs in place; a second run changes nothing.",
)
def migrate_cmd(
    root: Path | None,
    only: tuple[str, ...],
    home: Path | None,
    out: Path | None,
    known: Path | None,
    carried_away: Path | None,
    cutover: bool,
) -> None:
    """Migrate old library catalogs, customizations, and configs to the flat library layout."""
    from ..migrate import main as migrate_main

    argv: list[str] = []
    if root is not None:
        argv.extend(["--root", str(root)])
    if only:
        argv.append("--only")
        argv.extend(only)
    if home is not None:
        argv.extend(["--home", str(home)])
    if out is not None:
        argv.extend(["--out", str(out)])
    if known is not None:
        argv.extend(["--known", str(known)])
    if carried_away is not None:
        argv.extend(["--carried-away", str(carried_away)])
    if cutover:
        argv.append("--cutover")
    rc = migrate_main(argv)
    if rc:
        sys.exit(rc)
