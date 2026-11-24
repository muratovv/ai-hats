"""Render the live role catalog for injection into a prompt.

The initial-wizard used to carry a hand-maintained list of available roles
in its injection ("Available base roles — do NOT read yaml"). That list
drifted: new roles (e.g. ``dev-web``), project-local roles, and user roles
never appeared. Instead, the wizard injection now carries the
``<available_roles>`` placeholder, expanded at prompt-build time by
:func:`expand_role_catalog` with the **live** catalog the resolver actually sees.

``user_facing=True`` drops the two builtin layers a consuming project cannot
wear: ``core`` (engine-internal — the wizard must never recommend ``judge`` /
``role-auditor`` / itself) and ``ai-hats-dev`` (this repository's own
toolchain — ``maintainer`` / ``role-curator``, whose injections address
ai-hats' own source tree). It is a filter on RECOMMENDATION, not on
availability: any role stays selectable by name via ``ai-hats config set -r``.
Layer is derived from the resolved path. An old catalog role lives at
``<libroot>/roles/<name>``; a flat role is ``<layer>/<name>.yaml``. The
layer directory's name (``core`` / ``usage`` / ``ai-hats-dev``) classifies it.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from .paths.constants import LIBRARY_LAYERS

if TYPE_CHECKING:
    from .processing.roots import Root

ROLE_CATALOG_PLACEHOLDER = "<available_roles>"

# Builtin layers the wizard must not recommend from: `core` is engine-internal,
# `ai-hats-dev` is what this repository wears to develop itself.
_NON_RECOMMENDABLE_LAYERS = frozenset({"core", "ai-hats-dev"})


def _layer_of(role_path: Path) -> str:
    """Classify a resolved flat role path by its library layer.

    A flat role is ``<layer>/<name>.yaml`` (or nested under the layer). A builtin
    layer is named ``core`` / ``usage`` / ``ai-hats-dev``; anything else is user scope.
    """
    cursor = role_path.parent
    for _ in range(6):
        if cursor.name in LIBRARY_LAYERS:
            return cursor.name
        if cursor.parent == cursor:
            break
        cursor = cursor.parent
    return "user"


def render_role_catalog(roots: Sequence["Root"], *, user_facing: bool = True) -> str:
    """Render available flat roles as a compact markdown list.

    One line per role: ``- **name** — summary · _priorities_``. Sorted by
    name, so output is deterministic. With ``user_facing=True`` (the wizard case)
    roles from the ``core`` and ``ai-hats-dev`` layers are omitted.
    """
    from .processing.catalog import list_role_entries

    entries: list[str] = []
    for entry in list_role_entries(roots):
        if user_facing and _layer_of(entry.path) in _NON_RECOMMENDABLE_LAYERS:
            continue
        line = f"- **{entry.name}**"
        if entry.summary:
            line += f" — {entry.summary}"
        if entry.priorities:
            line += f" · _{', '.join(entry.priorities)}_"
        entries.append(line)
    return "\n".join(entries)


def expand_role_catalog(text: str, project_dir: Path) -> str:
    """Replace ``<available_roles>`` with the live user-facing catalog.

    Fast no-op when the placeholder is absent — every non-wizard prompt pays
    nothing.
    """
    if ROLE_CATALOG_PLACEHOLDER not in text:
        return text
    from .assembler import Assembler
    from .composition_seam import _candidate_roots

    asm = Assembler(project_dir)
    _, roots = _candidate_roots(asm, project_dir, [])
    catalog = render_role_catalog(roots, user_facing=True)
    return text.replace(ROLE_CATALOG_PLACEHOLDER, catalog)
