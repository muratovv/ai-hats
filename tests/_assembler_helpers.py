"""Shared Assembler test helpers (flat composition path)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ai_hats.assembler import Assembler
    from ai_hats_core import CompositionResult


def bump_pipeline(
    asm: "Assembler",
    *,
    force_v07_migration: bool = False,
    check_v07_branches: bool = False,
    run_diagnostics: bool = True,
) -> "CompositionResult | None":
    """Mirror ``cli/assembly.py::do_bump`` using flat composition."""
    from ai_hats.composition_seam import _candidate_plan
    from ai_hats.processing.slots import machine_active, read_slots

    asm._run_v07_migration(
        force=force_v07_migration,
        check_branches=check_v07_branches,
    )
    slots = read_slots(
        asm.project_dir,
        asm.project_config,
        [],
        active=machine_active(asm.layout.base / "local.yaml"),
    )
    role_name = slots.active or slots.default
    plan = None
    if role_name:
        _, plan, _ = _candidate_plan(asm.project_dir, role_name)
    asm._refresh(install_time=True, result=plan)
    if run_diagnostics:
        asm._run_diagnostics()
    return asm._plan_as_summary(plan) if plan is not None else None
