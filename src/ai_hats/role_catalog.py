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

from pathlib import Path
from typing import TYPE_CHECKING

from .models import ComponentType
from .paths.constants import LIBRARY_LAYERS

if TYPE_CHECKING:
    from .resolver import LibraryResolver

ROLE_CATALOG_PLACEHOLDER = "<available_roles>"

# Builtin layers the wizard must not recommend from: `core` is engine-internal,
# `ai-hats-dev` is what this repository wears to develop itself.
_NON_RECOMMENDABLE_LAYERS = frozenset({"core", "ai-hats-dev"})


def _layer_of(role_dir: Path) -> str:
    """Classify a resolved role path by its library layer.

    An old catalog role is ``<layer>/roles/<name>``. A flat role is a file,
    ``<layer>/<name>.yaml`` (or nested under the layer). A builtin layer is
    named ``core`` / ``usage`` / ``ai-hats-dev``; anything else is user scope.
    """
    cursor = role_dir.parent if role_dir.suffix == ".yaml" else role_dir.parent.parent
    for _ in range(6):
        if cursor.name in LIBRARY_LAYERS:
            return cursor.name
        if cursor.parent == cursor:
            break
        cursor = cursor.parent
    return "user"


def _summary_from_injection(injection: str) -> str:
    """One-line summary from a role injection: the first ``# …`` H1.

    Role injections open with ``# ROLE: <LABEL>`` — strip the ``#`` and the
    ``ROLE:`` prefix. Fallback: first non-empty line. Empty injection → "".
    """
    lines = injection.splitlines()
    for line in lines:
        stripped = line.strip()
        if stripped.startswith("#"):
            label = stripped.lstrip("#").strip()
            if label.upper().startswith("ROLE:"):
                label = label[len("ROLE:") :].strip()
            if label:
                return label
    for line in lines:
        if line.strip():
            return line.strip()
    return ""


def render_role_catalog(resolver: "LibraryResolver", *, user_facing: bool = True) -> str:
    """Render available roles as a compact markdown list.

    One line per role: ``- **name** — summary · _priorities_``. Sorted by
    name (``list_components`` is sorted), so output is deterministic. With
    ``user_facing=True`` (the wizard case) roles from the ``core`` and
    ``ai-hats-dev`` layers are omitted.
    """
    entries: list[str] = []
    for name in resolver.list_components(ComponentType.ROLE):
        role_dir = resolver.resolve(name, ComponentType.ROLE)
        if role_dir is None:
            continue
        if user_facing and _layer_of(role_dir) in _NON_RECOMMENDABLE_LAYERS:
            continue
        cfg = resolver.resolve_config(name, ComponentType.ROLE)
        summary = _summary_from_injection(cfg.injection) if cfg else ""
        priorities = ", ".join(cfg.priorities) if cfg and cfg.priorities else ""
        line = f"- **{name}**"
        if summary:
            line += f" — {summary}"
        if priorities:
            line += f" · _{priorities}_"
        entries.append(line)
    return "\n".join(entries)


def expand_role_catalog(text: str, project_dir: Path) -> str:
    """Replace ``<available_roles>`` with the live user-facing catalog.

    Fast no-op when the placeholder is absent — every non-wizard prompt pays
    nothing. Builds a resolver from ``project_dir`` (lazy ``Assembler`` import
    avoids a providers↔assembler import cycle).
    """
    if ROLE_CATALOG_PLACEHOLDER not in text:
        return text
    from .assembler import Assembler

    resolver = Assembler(project_dir).resolver
    catalog = render_role_catalog(resolver, user_facing=True)
    return text.replace(ROLE_CATALOG_PLACEHOLDER, catalog)
