"""Integrator compose seam — composes ONCE via flat processing, returns a CompositionPayload.

The single place launch and preview paths derive a composition: effective-role
resolution, unmigrated-catalog refusal, provider resolution, and cost pricing.
Bricks receive the ready payload; they never import the composition layer.
"""

from __future__ import annotations

import logging
from dataclasses import replace
from functools import partial
from pathlib import Path

from ai_hats_core.layout import ProjectLayout

from .composition_payload import CompositionPayload
from .diagnostics import Diagnostic

logger = logging.getLogger(__name__)


def make_session_manager(layout: ProjectLayout):
    """A run-path ``SessionManager`` with the real ``EnvironmentRecovery`` wired."""
    from ai_hats_observe import SessionManager

    from .environment_recovery import EnvironmentRecovery

    return SessionManager(
        layout.root,
        runs_dir=layout.sessions.runs,
        recovery=EnvironmentRecovery(layout),
    )


class RoleNotFoundError(Exception):
    """Raised by the compose seam when an explicitly requested base role is unknown."""

    def __init__(self, role: str, available: list[str]) -> None:
        self.role = role
        self.available = available
        super().__init__(f"Role {role!r} not found")


class MissingProviderError(RuntimeError):
    """Raised by the compose seam when no provider is configured at all."""

    def __init__(self, available: list[str]) -> None:
        self.available = available
        super().__init__(
            "no provider configured in ai-hats.yaml. Run: ai-hats config set -p <provider>"
        )


def _effective_provider(cfg, override: str | None) -> str:
    """The provider-fallback chain: override → cfg.provider, loud when absent."""
    eff = override or cfg.provider
    if not eff:
        from .surface_registry import surface_names

        raise MissingProviderError(surface_names())
    return eff


def _first_term(text: str | None) -> str | None:
    if not text:
        return None
    for token in text.split():
        if token not in {"+", "-"}:
            return token
    return None


def _reported_role(expression: str | None, identity: str) -> str:
    """The base a branch and a report carry. The expression stays on the plan."""
    return _first_term(expression) or _first_term(identity) or identity


def _missing_base_role(looked_up: str | None, exc: BaseException) -> bool:
    """RoleNotFound only when the missing name is the base, not a later term."""
    if not looked_up or "unknown name" not in str(exc):
        return False
    names = [token for token in looked_up.split() if token not in {"+", "-"}]
    return bool(names) and f"unknown name '{names[0]}'" in str(exc)


def _unknown_role(project_dir: Path, exc: BaseException, hinted: str | None) -> RoleNotFoundError:
    import re

    from .assembler import Assembler
    from .processing.catalog import list_roles

    match = re.search(r"unknown name '([^']+)'", str(exc))
    role = match.group(1) if match else (hinted or "")
    asm = Assembler(project_dir)
    _, roots = _candidate_roots(asm, project_dir, [])
    available = list_roles(roots)
    return RoleNotFoundError(role, available)


def _reraise_flat(project_dir: Path, looked_up: str | None, exc: BaseException, *, strict: bool):
    if strict and _missing_base_role(looked_up, exc):
        raise _unknown_role(project_dir, exc, looked_up) from exc
    raise exc


def _fresh_roots(chain: list[Path], paths: list[Path]) -> list[Path]:
    """Directories not already searched, in the order they were named."""
    on_chain = {path.resolve() for path in chain}
    fresh: list[Path] = []
    for path in paths:
        if not path.is_dir():
            continue
        resolved = path.resolve()
        if resolved in on_chain:
            continue
        on_chain.add(resolved)
        fresh.append(path)
    return fresh


def _insert_user_library_paths(
    chain: list[Path],
    user_paths: list[Path],
    *,
    project_dir: Path,
    prefer_cwd: bool,
    cwd: Path | None,
    remap: tuple[Path, Path] | None,
) -> list[Path]:
    """User ``library.paths`` follow ``~/.ai-hats`` and precede every project root."""
    from .library_paths import _repoint, user_global_library_paths
    from .paths import builtin_library_layers
    from .skill_sources import skill_source_roots

    fresh = _fresh_roots(chain, user_paths)
    if not fresh:
        return chain
    leading = {
        path.resolve()
        for path in builtin_library_layers(project_dir, prefer_cwd=prefer_cwd, cwd=cwd)
    }
    leading.update(path.resolve() for path in skill_source_roots())
    leading.update(_repoint(path, remap).resolve() for path in user_global_library_paths())
    insert_at = 0
    for path in chain:
        if path.resolve() not in leading:
            break
        insert_at += 1
    return [*chain[:insert_at], *fresh, *chain[insert_at:]]


def _insert_project_library_paths(
    chain: list[Path],
    project_paths: list[Path],
    *,
    project_dir: Path,
    cwd: Path | None,
) -> list[Path]:
    """Project ``library.paths`` precede ``<project>/libraries``."""
    from .library_paths import worktree_local_libraries

    fresh = _fresh_roots(chain, project_paths)
    if not fresh:
        return chain
    local = worktree_local_libraries(project_dir, cwd) or (project_dir / "libraries")
    if local.is_dir():
        resolved = local.resolve()
        for index, path in enumerate(chain):
            if path.resolve() == resolved:
                return [*chain[:index], *fresh, *chain[index:]]
    return [*chain, *fresh]


def _candidate_roots(asm, project_dir: Path, diagnostics: list[Diagnostic]):
    """The flat root chain, with user ``library.paths`` among the user roots."""
    from pathlib import Path as FilePath

    from .library_paths import (
        _repoint,
        _worktree_remap,
        user_global_library_paths,
        worktree_local_libraries,
    )
    from .paths import builtin_library_root
    from .processing import candidate_roots
    from .processing.roots import root_owner
    from .processing.slots import machine_active, read_slots
    from .provenance import ComponentLayer

    slots = read_slots(
        project_dir,
        asm.project_config,
        diagnostics,
        active=machine_active(asm.layout.local_config),
    )
    here = asm.cwd if asm.cwd is not None else FilePath.cwd()
    remap = _worktree_remap(project_dir, here)
    user_configured = [_repoint(path, remap) for path in slots.user_paths]
    user_roots = [
        *(_repoint(path, remap) for path in user_global_library_paths()),
        *user_configured,
    ]
    project_roots: list[FilePath] = []
    for configured in asm.project_config.library_paths:
        path = FilePath(configured).expanduser()
        resolved = path.resolve() if path.is_absolute() else (project_dir / path).resolve()
        project_roots.append(_repoint(resolved, remap))
    project_roots.extend(_repoint(path, remap) for path in slots.project_paths)
    local = worktree_local_libraries(project_dir, here) or (project_dir / "libraries")
    if local.is_dir():
        project_roots.append(local.resolve())

    def owner_of(path: FilePath) -> ComponentLayer:
        return root_owner(
            path,
            project_dir=project_dir,
            user_roots=user_roots,
            project_roots=project_roots,
        )

    chain = _insert_user_library_paths(
        list(asm.library_paths),
        user_configured,
        project_dir=project_dir,
        prefer_cwd=asm.prefer_cwd,
        cwd=asm.cwd,
        remap=remap,
    )
    chain = _insert_project_library_paths(
        chain,
        [_repoint(path, remap) for path in slots.project_paths],
        project_dir=project_dir,
        cwd=here,
    )
    roots = candidate_roots(
        chain,
        builtin_root=builtin_library_root(project_dir, prefer_cwd=True, cwd=here),
        owner_of=owner_of,
    )
    return slots, roots


def _refuse_unmigrated(project_dir: Path, roots) -> None:
    """Any root that still carries an old catalog refuses. The migrator is not run."""
    from .paths.constants import LIBRARY_LAYERS
    from .processing.errors import ProcessingError

    del project_dir
    for root in roots:
        old_file = (
            next((root.path / "roles").glob("*/config.yaml"), None)
            if (root.path / "roles").is_dir()
            else None
        )
        if old_file is None and (root.path / "traits").is_dir():
            old_file = next((root.path / "traits").glob("*/config.yaml"), None)
        if old_file is None and (root.path / "rules").is_dir():
            old_file = next((root.path / "rules").rglob("rule.md"), None)
        if old_file is None:
            continue
        if root.path.name in LIBRARY_LAYERS:
            cmd = f"python scripts/migrate_experimental.py --root {root.path.parent} --cutover"
        elif root.path.name == ".ai-hats":
            cmd = (
                f"python scripts/migrate_experimental.py --home {root.path} "
                f"--out {root.path / 'library'}"
            )
        else:
            cmd = f"python scripts/migrate_experimental.py --root {root.path} --cutover"
        raise ProcessingError(f"{old_file}: old library catalog — run {cmd}")


def _append_user_rules(plan, layout, paths):
    """Legacy schema-4 ``user-rules/*.md`` follow library rules until migrated."""
    from .placeholders import expand_path_placeholders
    from .role_catalog import expand_role_catalog
    from .surfaces import PromptBlock, PromptMember

    members = []
    for path in paths:
        try:
            body = path.read_text()
        except OSError:
            continue
        if not body.strip():
            continue
        text = expand_role_catalog(expand_path_placeholders(body, layout), layout.root)
        members.append(PromptMember(f"rules::{path.stem}", text, path.stem))
    if not members:
        return plan
    prompt = replace(
        plan.prompt, blocks=(*plan.prompt.blocks, PromptBlock("USER RULES", tuple(members)))
    )
    return replace(plan, prompt=prompt)


def _candidate_plan(
    project_dir: Path,
    expression: str | None,
    *,
    prefer_cwd: bool = True,
    cwd: Path | None = None,
):
    """Compose the flat plan only. Gates read its hooks and do not need a provider."""
    from .assembler import Assembler
    from .processing import ProcessingError, compose

    asm = Assembler(project_dir, prefer_cwd=prefer_cwd, cwd=cwd)
    diagnostics: list[Diagnostic] = []
    slots, roots = _candidate_roots(asm, project_dir, diagnostics)
    _refuse_unmigrated(project_dir, roots)
    if not roots:
        raise ProcessingError(
            f"{project_dir}: no library root to read — "
            "python scripts/migrate_experimental.py --root <library> --cutover"
        )
    plan = compose(
        expression or None,
        roots,
        layout=asm.layout,
        diagnostics=diagnostics,
        default=slots.default,
        active=slots.active,
    )
    if asm.project_config.schema_version < 5 and not any(
        (root.path / "overrides" / "user-rules.yaml").is_file() for root in roots
    ):
        plan = _append_user_rules(plan, asm.layout, asm.user_rules())
    return asm, plan, tuple(diagnostics)


def _candidate_composed(
    project_dir: Path,
    expression: str | None,
    provider: str | None,
    *,
    cwd: Path | None = None,
):
    """The flat plan plus the surface a launch or preview renders with."""
    from .surface_registry import get_surface

    asm, plan, diagnostics = _candidate_plan(project_dir, expression, cwd=cwd)
    surface = get_surface(_effective_provider(asm.project_config, provider))
    return asm, plan, diagnostics, surface


def _candidate_preview(
    project_dir: Path,
    expression: str | None,
    provider: str | None,
    *,
    cwd: Path | None = None,
) -> CompositionPayload:
    """Read-only payload. No session factories: nothing is launched."""
    asm, plan, diagnostics, surface = _candidate_composed(
        project_dir, expression, provider, cwd=cwd
    )
    return CompositionPayload(
        result=None,
        provider=surface,
        effective_role=_reported_role(expression, plan.identity),
        role_expression=plan.identity,
        plan=plan,
        layout=asm.layout,
        diagnostics=diagnostics,
    )


def _candidate_launch(
    project_dir: Path, expression: str | None, provider: str | None
) -> CompositionPayload:
    """Launch payload for an expression. The expression is not written as a role."""
    from ai_hats_observe import AuditWriter, Session

    asm, plan, diagnostics, surface = _candidate_composed(project_dir, expression, provider)
    return CompositionPayload(
        result=None,
        provider=surface,
        effective_role=_reported_role(expression, plan.identity),
        role_expression=plan.identity,
        plan=plan,
        layout=asm.layout,
        hooks=asm.hooks,
        static_cost_analyzer=_plan_cost_analyzer(plan),
        channel=asm.project_config.harness.channel.value,
        diagnostics=diagnostics,
        session_factory=Session,
        audit_writer_factory=partial(AuditWriter, parser=surface.transcript_parser()),
        transcript_resolver=surface.resolve_transcript,
    )


def build_composition_payload(
    project_dir: Path,
    *,
    role_override: str | None = None,
    provider_name: str | None = None,
    interactive: bool = False,
    strict: bool = True,
    experimental: bool = False,
) -> CompositionPayload:
    """Launch payload from the flat library. An unmigrated catalog is a refusal."""
    from .processing.errors import ProcessingError

    del experimental, interactive  # flat launch does not persist the role
    try:
        return _candidate_launch(project_dir, role_override, provider_name)
    except ProcessingError as exc:
        _reraise_flat(project_dir, role_override, exc, strict=strict)


def build_preview_payload(
    project_dir: Path,
    *,
    role: str | None = None,
    provider: str | None = None,
    experimental: bool = False,
    cwd: Path | None = None,
) -> CompositionPayload:
    """Read-only payload for preview surfaces (``show-prompt``, ``dry-run``, ``list tokens``)."""
    from .processing.errors import ProcessingError

    del experimental
    try:
        return _candidate_preview(project_dir, role, provider, cwd=cwd)
    except ProcessingError as exc:
        _reraise_flat(project_dir, role, exc, strict=True)


def armed_plan(project_dir: Path, role: str | None):
    """The flat plan when it carries hooks, else ``None`` (nothing to arm)."""
    _asm, plan, _diagnostics = _candidate_plan(project_dir, role, prefer_cwd=False, cwd=project_dir)
    if plan.hooks.runtime or plan.hooks.external:
        return plan
    return None


def startup_compose(payload):
    """Startup checks read ``payload.plan`` directly; no legacy composer result."""
    del payload
    return lambda _project_dir: None


def _static_record(role: str, breakdown) -> dict:
    return {
        "role": role,
        "total_tokens": breakdown.total_tokens,
        "always_on_tokens": breakdown.always_on_tokens,
        "on_demand_tokens": breakdown.on_demand_tokens,
        "exact": breakdown.exact,
        "components": [
            {
                "name": c.name,
                "category": c.category,
                "tokens": c.tokens,
                "always_on_tokens": c.always_on_tokens,
                "on_demand_tokens": c.on_demand_tokens,
            }
            for c in breakdown.components
        ],
    }


def _plan_cost_analyzer(plan):
    """Price the plan the session rendered. The expression is not a role."""

    def analyze(role: str) -> dict | None:
        from .costs import analyze_plan

        return _static_record(role, analyze_plan(plan, exact=False))

    return analyze


def resolve_provider_for_help(
    provider_name: str | None, role_name: str | None, *, project_dir: Path | None = None
):
    """Best-effort provider resolution for CLI help (e.g., ai-hats --help)."""
    from .surface_registry import get_surface

    if provider_name:
        try:
            return get_surface(provider_name)
        except Exception:  # silent-ok: best-effort provider resolution for --help
            return None

    if role_name and project_dir is not None:
        try:
            from .assembler import Assembler

            eff = Assembler(project_dir).project_config.provider
            if eff:
                return get_surface(eff)
        except Exception:  # silent-ok: best-effort provider resolution for --help  # noqa: S110
            pass

    return None
