"""Integrator compose seam — composes ONCE, returns a CompositionPayload.

The single place launch paths derive a composition for prompt delivery
(ADR-0005 D1): effective-role resolution, role-existence validation, the HITL
first-run ``set_role`` side effect, the audit snapshot (walking assembler
internals is legal HERE, never in bricks), and provider resolution. Bricks
receive the ready payload; they never import the composition layer.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path

from ai_hats_core.layout import ProjectLayout
from typing import TYPE_CHECKING

from .composition_payload import CompositionPayload
from .diagnostics import Diagnostic

if TYPE_CHECKING:
    from ai_hats_core import CompositionResult
    from .models import OverlayConfig
    from .role_spec import RoleSpec
    from .surfaces import CompositionPlan

logger = logging.getLogger(__name__)


def make_session_manager(layout: ProjectLayout):
    """A run-path ``SessionManager`` with the real ``EnvironmentRecovery`` wired.

    observe defaults to a package-pure no-op recovery; the integrator
    injects the version-GC recovery at this seam so it fires at the
    ``create_session`` chokepoint on every run. Read-only ``session``
    CLI paths never create sessions, so they keep the bare no-op default.
    """
    from .environment_recovery import EnvironmentRecovery
    from ai_hats_observe import SessionManager

    return SessionManager(
        layout.root,
        runs_dir=layout.sessions.runs,
        recovery=EnvironmentRecovery(layout),
    )


class RoleNotFoundError(Exception):
    """Raised by the compose seam when an explicitly requested role is unknown.

    Carries the requested name plus the sorted list of available role names so
    the CLI handler can render a friendly error without re-querying the
    resolver (moved from ``pipeline.steps.compose`` — validation
    now happens at the seam, before any pipeline runs).
    """

    def __init__(self, role: str, available: list[str]) -> None:
        self.role = role
        self.available = available
        super().__init__(f"Role {role!r} not found")


def _runtime_overlay(resolver, spec: RoleSpec) -> OverlayConfig | None:
    """Build an ephemeral OverlayConfig from a RoleSpec, mapping names to component kinds."""
    import difflib

    if not spec.adds and not spec.removes:
        return None

    from .models import ComponentType, OverlayConfig
    from .role_spec import RoleSpecError

    traits = set(resolver.list_components(ComponentType.TRAIT))
    skills = set(resolver.list_components(ComponentType.SKILL))
    rules = set(resolver.list_components(ComponentType.RULE))
    roles = set(resolver.list_components(ComponentType.ROLE))

    adds_by_kind: dict[str, list[str]] = {"trait": [], "skill": [], "rule": []}
    removes_by_kind: dict[str, list[str]] = {"trait": [], "skill": [], "rule": []}

    all_kinds = [
        ("trait", traits),
        ("skill", skills),
        ("rule", rules),
    ]

    for op_names, target_dict in [(spec.adds, adds_by_kind), (spec.removes, removes_by_kind)]:
        for name in op_names:
            matches = [kind for kind, comp_set in all_kinds if name in comp_set]
            if len(matches) == 1:
                target_dict[matches[0]].append(name)
            elif len(matches) > 1:
                kinds_str = " and a ".join(matches)
                raise RoleSpecError(f"{name!r} is ambiguous — it is both a {kinds_str}")
            else:
                if name in roles:
                    raise RoleSpecError(
                        f"{name!r} is a role — only traits, rules and skills can be mixed in at runtime"
                    )

                all_known = sorted(traits | skills | rules)
                suggestions = difflib.get_close_matches(name, all_known, n=3)
                sugg_str = (
                    f". Did you mean: {', '.join(repr(s) for s in suggestions)}?"
                    if suggestions
                    else ""
                )
                raise RoleSpecError(f"{name!r} is not a known trait, rule or skill{sugg_str}")

    return OverlayConfig(
        add_traits=adds_by_kind["trait"],
        add_skills=adds_by_kind["skill"],
        add_rules=adds_by_kind["rule"],
        remove_traits=removes_by_kind["trait"],
        remove_skills=removes_by_kind["skill"],
        remove_rules=removes_by_kind["rule"],
    )


def _project_context(
    project_dir: Path,
    role_override: str | None,
    *,
    prefer_cwd: bool = False,
    cwd: Path | None = None,
):
    """Assembler + cfg + THE role-fallback chain (override → active → default) + runtime overlay.

    The single home for the chain — build / preview / carry all resolve
    through here instead of growing copies (review 2026-07-04).

    ``prefer_cwd`` belongs to read-only callers alone: letting a
    worktree's own library win is correct only when nothing is written. It rides
    the Assembler's own parameter: a prebuilt list passed as ``extra`` duplicated
    the builtin + user-global layers, which last-wins then let outrank
    project-configured — a preview layered unlike the session.
    """
    from .assembler import Assembler
    from .role_spec import parse_role_spec

    asm = Assembler(project_dir, prefer_cwd=prefer_cwd, cwd=cwd)
    cfg = asm.project_config
    spec = parse_role_spec(role_override) if role_override else None
    effective_role = (spec.role if spec else None) or cfg.active_role or cfg.default_role
    runtime_overlay = _runtime_overlay(asm.resolver, spec) if spec else None
    return asm, cfg, effective_role, runtime_overlay, spec


class MissingProviderError(RuntimeError):
    """Raised by the compose seam when no provider is configured at all.

    The sibling of ``UnknownSurfaceError`` (a *named* provider absent from the
    registry) for the *unnamed* case; carries ``available`` so the CLI handler
    renders without re-querying the registry. Subclasses ``RuntimeError`` so
    ``config show-prompt``'s broad catch keeps working — the same
    backwards-compat move as ``UnknownSurfaceError(ValueError)``.
    """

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


def _compose_validated(
    asm,
    effective_role,
    *,
    runtime_overlay: OverlayConfig | None = None,
    explicit_role: str | None,
    spec: RoleSpec | None = None,
    diagnostics: list[Diagnostic] | None = None,
):
    """Compose via the facade; an explicitly requested role validates existence
    before (``RoleNotFoundError``). Loss is refused by ``compose_to_run`` for
    every role. The former ``explicit_role``-only check tolerated the losses of
    a role read from config — the arm every real session takes."""
    from .materialize import compose_to_run

    if explicit_role:
        from .models import ComponentType

        base_role = spec.role if spec else explicit_role
        available = asm.resolver.list_components(ComponentType.ROLE)
        if base_role not in available:
            raise RoleNotFoundError(base_role, available)

    if runtime_overlay is not None:
        return compose_to_run(
            asm, effective_role, runtime_overlay=runtime_overlay, diagnostics=diagnostics
        )
    return compose_to_run(asm, effective_role, diagnostics=diagnostics)


def _maybe_sync_active_role(
    asm,
    cfg,
    effective_role,
    eff_provider,
    *,
    interactive,
    role_override,
    warnings_sink=None,
    result=None,
):
    """HITL first-run / provider-switch: persist ``active_role`` before the
    session starts (hoisted from ``WrapRunner.run``, semantics intact).

    ``warnings_sink`` collects the set_role materialize warnings so the caller can
    route them through the read-hold instead of a bare pre-launch print.
    ``result`` is the seam's composition of ``effective_role``."""
    first_run_hitl = interactive and effective_role and not role_override
    if first_run_hitl and (not cfg.active_role or cfg.provider != eff_provider):
        asm.set_role(effective_role, eff_provider, warnings_sink=warnings_sink, result=result)
        return asm.project_config
    return cfg


def _unknown_role(project_dir: Path, exc: BaseException, hinted: str | None) -> RoleNotFoundError:
    import re

    from .assembler import Assembler
    from .models import ComponentType

    match = re.search(r"unknown name '([^']+)'", str(exc))
    role = match.group(1) if match else (hinted or "")
    available = Assembler(project_dir).resolver.list_components(ComponentType.ROLE)
    return RoleNotFoundError(role, available)


def _candidate_missed_an_old_role(exc: BaseException) -> bool:
    text = str(exc)
    return "unknown name" in text or "needs an expression" in text


def _missing_base_role(looked_up: str | None, exc: BaseException) -> bool:
    """RoleNotFound only when the missing name is the base, not a later term."""
    if not looked_up or "unknown name" not in str(exc):
        return False
    names = [token for token in looked_up.split() if token not in {"+", "-"}]
    return bool(names) and f"unknown name '{names[0]}'" in str(exc)


def _role_name(project_dir: Path, role_override: str | None) -> str:
    """The role a reference fixture would compose: the override, else the config."""
    if role_override:
        return role_override.split("+", 1)[0].strip()
    from .assembler import Assembler

    cfg = Assembler(project_dir).project_config
    raw = cfg.active_role or cfg.default_role or ""
    return raw.split("+", 1)[0].strip()


def _old_catalog_role(project_dir: Path, role_override: str | None) -> bool:
    """True only for an old ``roles/<name>/config.yaml``, not a flat composite."""
    from .assembler import Assembler

    base = _role_name(project_dir, role_override)
    if not base:
        return False
    return any(
        (root / "roles" / base / "config.yaml").is_file()
        for root in Assembler(project_dir).library_paths
    )


def _reference_payload(
    project_dir: Path,
    *,
    role_override: str | None,
    provider_name: str | None,
    interactive: bool,
    strict: bool,
) -> CompositionPayload:
    """The pre-flat launch, kept for fixture roles the flat library does not know."""
    from ai_hats_observe import AuditWriter, Session
    from .surface_registry import get_surface

    asm, cfg, effective_role, runtime_overlay, spec = _project_context(project_dir, role_override)
    diagnostics: list[Diagnostic] = []
    result = _compose_validated(
        asm,
        effective_role,
        runtime_overlay=runtime_overlay,
        explicit_role=role_override if strict else None,
        spec=spec,
        diagnostics=diagnostics,
    )
    eff_provider = _effective_provider(cfg, provider_name)
    provider = get_surface(eff_provider)
    startup_warnings: list[str] = []
    cfg = _maybe_sync_active_role(
        asm,
        cfg,
        effective_role,
        eff_provider,
        interactive=interactive,
        role_override=role_override,
        warnings_sink=startup_warnings,
        result=result,
    )
    from .role_spec import format_role_spec
    from .surfaces import adapt

    role_expression = format_role_spec(
        effective_role,
        spec.adds if spec else (),
        spec.removes if spec else (),
    )
    plan = adapt(
        result,
        identity=role_expression,
        layout=asm.layout,
        resolver=asm.resolver,
        overlays=_labelled_overlays(asm, effective_role, runtime_overlay),
        diagnostics=diagnostics,
    )
    return CompositionPayload(
        result=result,
        provider=provider,
        effective_role=effective_role,
        role_expression=role_expression,
        plan=plan,
        layout=asm.layout,
        hooks=asm.hooks,
        static_cost_analyzer=_static_cost_analyzer(project_dir),
        channel=cfg.harness.channel.value,
        startup_warnings=tuple(startup_warnings),
        diagnostics=tuple(diagnostics),
        session_factory=Session,
        audit_writer_factory=partial(AuditWriter, parser=provider.transcript_parser()),
        transcript_resolver=provider.resolve_transcript,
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
    """Launch payload. The flat library wins; an old-form fixture role still composes."""
    from .processing.errors import ProcessingError

    del experimental
    try:
        return _candidate_launch(project_dir, role_override, provider_name)
    except ProcessingError as exc:
        named = _role_name(project_dir, None)
        if role_override is None and named and "needs an expression" in str(exc):
            try:
                return _candidate_launch(project_dir, named, provider_name)
            except ProcessingError as retry:
                exc = retry
        looked_up = role_override or named
        if not _candidate_missed_an_old_role(exc) or not _old_catalog_role(project_dir, looked_up):
            if strict and _missing_base_role(looked_up, exc):
                raise _unknown_role(project_dir, exc, looked_up) from exc
            raise
        return _reference_payload(
            project_dir,
            role_override=role_override,
            provider_name=provider_name,
            interactive=interactive,
            strict=strict,
        )


@dataclass(frozen=True)
class PlanPreview:
    """A role composed read-only and adapted into its plan — what ``show-prompt``
    renders and ``list tokens`` prices, before any provider enters."""

    result: CompositionResult
    plan: CompositionPlan
    effective_role: str
    role_expression: str
    layout: ProjectLayout
    diagnostics: tuple[Diagnostic, ...]


def _preview_context(
    project_dir: Path, role: str | None, *, prefer_cwd: bool = True, cwd: Path | None = None
):
    asm, cfg, eff_role, runtime_overlay, spec = _project_context(
        project_dir, role, prefer_cwd=prefer_cwd, cwd=cwd
    )
    if not eff_role:
        raise RuntimeError(
            "materialize_system_prompt: no role to materialize "
            "(no --role override, no active_role/default_role in "
            "ai-hats.yaml). Set one or pass `role=...` to the step."
        )
    return asm, cfg, eff_role, runtime_overlay, spec


def _compose_plan(asm, eff_role: str, runtime_overlay, spec) -> PlanPreview:
    from .materialize import compose_to_run
    from .surfaces import adapt
    from .role_spec import format_role_spec

    diagnostics: list[Diagnostic] = []
    if runtime_overlay is not None:
        result = compose_to_run(
            asm, eff_role, runtime_overlay=runtime_overlay, diagnostics=diagnostics
        )
    else:
        result = compose_to_run(asm, eff_role, diagnostics=diagnostics)
    role_expression = format_role_spec(
        eff_role, spec.adds if spec else (), spec.removes if spec else ()
    )
    plan = adapt(
        result,
        identity=role_expression,
        layout=asm.layout,
        resolver=asm.resolver,
        overlays=_labelled_overlays(asm, eff_role, runtime_overlay),
        diagnostics=diagnostics,
    )
    return PlanPreview(
        result=result,
        plan=plan,
        effective_role=eff_role,
        role_expression=role_expression,
        layout=asm.layout,
        diagnostics=tuple(diagnostics),
    )


def build_plan_preview(
    project_dir: Path, *, role: str | None = None, prefer_cwd: bool = True
) -> PlanPreview:
    """Compose ``role`` (or the project's active one) through the same overlay
    pass a session takes, with no provider required — a price needs none.

    ``prefer_cwd`` follows the caller's question: a read-only CLI answers about
    the checkout the person stands in (the default), while a measurement of a
    session answers about the project, as that session's own compose did.

    Raises ``RuntimeError`` when no role can be resolved.
    """
    asm, _cfg, eff_role, runtime_overlay, spec = _preview_context(
        project_dir, role, prefer_cwd=prefer_cwd
    )
    return _compose_plan(asm, eff_role, runtime_overlay, spec)


def build_preview_payload(
    project_dir: Path,
    *,
    role: str | None = None,
    provider: str | None = None,
    experimental: bool = False,
    cwd: Path | None = None,
) -> CompositionPayload:
    """Read-only payload for the ``materialize_system_prompt`` preview surface.

    No ``set_role`` side effect, no hooks/analyzer — pure "what would the
    agent see". Raises ``RuntimeError`` (the no-role case) or its
    ``MissingProviderError`` subclass, both of which ``config show-prompt``
    renders as a friendly exit 2.

    The flat library wins. An old-form fixture role still previews through the composer.
    """
    from .processing.errors import ProcessingError
    from .surface_registry import get_surface

    del experimental
    try:
        return _candidate_preview(project_dir, role, provider, cwd=cwd)
    except ProcessingError as exc:
        named = _role_name(project_dir, None)
        if role is None and named and "needs an expression" in str(exc):
            try:
                return _candidate_preview(project_dir, named, provider, cwd=cwd)
            except ProcessingError as retry:
                exc = retry
        looked_up = role or named
        if not _candidate_missed_an_old_role(exc) or not _old_catalog_role(project_dir, looked_up):
            if _missing_base_role(looked_up, exc):
                raise _unknown_role(project_dir, exc, looked_up) from exc
            raise
        asm, cfg, eff_role, runtime_overlay, spec = _preview_context(project_dir, role, cwd=cwd)
        eff_provider = _effective_provider(cfg, provider)
        shown = _compose_plan(asm, eff_role, runtime_overlay, spec)
        return CompositionPayload(
            result=shown.result,
            provider=get_surface(eff_provider),
            effective_role=shown.effective_role,
            role_expression=shown.role_expression,
            plan=shown.plan,
            layout=shown.layout,
            diagnostics=shown.diagnostics,
        )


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
    """The candidate chain, with user ``library.paths`` among the user roots."""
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
    """A shipped-style layer that still has both old catalogs refuses.

    A fixture directory that only holds ``roles/<name>/config.yaml`` stays on
    the reference fallback. The migrator is not run.
    """
    from .paths.constants import LIBRARY_LAYERS
    from .processing.errors import ProcessingError

    del project_dir
    for root in roots:
        if root.path.name not in LIBRARY_LAYERS:
            continue
        roles = root.path / "roles"
        traits = root.path / "traits"
        if not roles.is_dir() or not traits.is_dir():
            continue
        old_role = next(roles.glob("*/config.yaml"), None)
        old_trait = next(traits.glob("*/config.yaml"), None)
        if old_role is None or old_trait is None:
            continue
        raise ProcessingError(
            f"{old_role}: old library catalog — run "
            f"python scripts/migrate_experimental.py --root {root.path.parent} --cutover"
        )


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


def _overlay_role(expression: str | None, slots) -> str | None:
    """The role name customizations are stored under."""
    if expression and not expression.lstrip().startswith(("+", "-")):
        return _first_term(expression)
    return _first_term(slots.active) or _first_term(slots.default) or _first_term(expression)


def _overlay_delta(asm, role: str) -> tuple[str, tuple[tuple[str, str], ...], tuple[str, ...]]:
    """Global then project: a leading-sign suffix, who added each name, append text."""
    parts: list[str] = []
    added: list[tuple[str, str]] = []
    texts: list[str] = []
    layers = (
        (asm._get_global_overlay(role), "global"),
        (asm._get_overlay(role), "project"),
    )
    for layer, label in layers:
        if layer is None:
            continue
        for name in (*layer.remove_traits, *layer.remove_rules, *layer.remove_skills):
            parts.extend(("-", name))
        for name in (*layer.add_traits, *layer.add_rules, *layer.add_skills):
            parts.extend(("+", name))
            added.append((name, label))
        text = layer.injection_append.strip()
        if text:
            texts.append(text)
    return " ".join(parts), tuple(added), tuple(texts)


def _attribute_overlay_adds(plan, added: tuple[tuple[str, str], ...]):
    """A term the expression added at the top was brought by the overlay, not the role."""
    if not added:
        return plan
    rows = []
    changed = False
    for entry in plan.trace:
        label = None
        if entry.removed_by is None and entry.brought_by == plan.identity:
            for name, layer in added:
                if entry.term == name or entry.term.endswith(f"::{name}"):
                    label = layer
        if label is None:
            rows.append(entry)
            continue
        changed = True
        rows.append(replace(entry, brought_by=f"overrides::{label}"))
    return replace(plan, trace=tuple(rows)) if changed else plan


def _append_overlay_text(plan, texts: tuple[str, ...]):
    """``injection_append`` is prose, not a library term: it rides the prompt tail."""
    if not texts:
        return plan
    from .surfaces import PromptBlock, PromptMember

    member = PromptMember(name="overrides::injection", text="\n\n".join(texts), heading=None)
    prompt = replace(plan.prompt, blocks=(*plan.prompt.blocks, PromptBlock(None, (member,))))
    return replace(plan, prompt=prompt)


def _append_user_rules(plan, layout, paths):
    """Project ``user-rules/*.md`` follow the library rules. An empty dir adds no block."""
    from .placeholders import expand_path_placeholders
    from .role_catalog import expand_role_catalog
    from .surfaces import PromptBlock, PromptMember

    members = []
    for path in paths:
        try:
            body = path.read_text()
        except OSError:
            continue  # the reference reader skips an unreadable file too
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
    """The plan only. A gate reads its hooks and does not need a provider."""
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
    role = _overlay_role(expression, slots)
    suffix, added, texts = _overlay_delta(asm, role) if role else ("", (), ())
    expr = f"{expression} {suffix}" if expression and suffix else (suffix or expression)
    plan = compose(
        expr or None,
        roots,
        layout=asm.layout,
        diagnostics=diagnostics,
        default=slots.default,
        active=slots.active,
    )
    plan = _append_overlay_text(_attribute_overlay_adds(plan, added), texts)
    plan = _append_user_rules(plan, asm.layout, asm.user_rules())
    return asm, plan, tuple(diagnostics)


def _candidate_composed(
    project_dir: Path,
    expression: str | None,
    provider: str | None,
    *,
    cwd: Path | None = None,
):
    """The candidate plan plus the surface a launch or a preview renders with."""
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
    """Read-only candidate payload. No session factories: nothing is launched."""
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


def _labelled_overlays(assembler, role_name: str, runtime_overlay: OverlayConfig | None):
    """The layers the composer applied to ``role_name``, each with its label.

    The same walk ``_get_overlay_provenance`` takes; the adapter's trace names
    the layer that brought or removed a term by it.
    """
    layers = [
        (assembler._get_global_overlay(role_name), "global"),
        (assembler._get_overlay(role_name), "project"),
        (runtime_overlay, "runtime"),
    ]
    return [(layer, label) for layer, label in layers if layer is not None]


def armed_plan(project_dir: Path, role: str | None):
    """The candidate plan when it carries hooks, else ``None`` (nothing to arm).

    Callers that still ask :func:`compose_for_checks` for a ``CompositionResult``
    hit the tripwire below: there is no projection back into that value.
    """
    from .processing.errors import ProcessingError

    # A caller-supplied checkout would aim the gate at the worktree's copy.
    try:
        _asm, plan, _diagnostics = _candidate_plan(
            project_dir, role, prefer_cwd=False, cwd=project_dir
        )
    except ProcessingError as exc:
        # schema 4 stores the role on default_role, not library.default
        named = _role_name(project_dir, None) if role is None else ""
        if not named or "needs an expression" not in str(exc):
            raise
        _asm, plan, _diagnostics = _candidate_plan(
            project_dir, named, prefer_cwd=False, cwd=project_dir
        )
    if plan.hooks.runtime or plan.hooks.external:
        return plan
    return None


def compose_for_checks(
    project_dir: Path, role: str | None = None, *, dsl: str = ""
) -> CompositionResult | None:
    """Fail-CLOSED compose for both gate channels — ``checks:`` and the git gates.

    ``role`` is the session's own role expression when a session is asking, and
    ``None`` only outside one — where ``active_role`` genuinely is the answer.
    It used to be hardcoded ``None``, so a session launched with
    ``--role`` had its gates composed from whatever the config still said.

    The exact opposite of :func:`compose_for_carry` below, and deliberately so:
    carry degrades to ``None`` because trouble there must never block a worktree,
    while a gate that cannot compose must refuse — silence is HYP-078 (ADR-0019
    D9 / R6). ``result.errors`` is left to the caller.

    ``None`` for a project with **no active role** is not an exception to that.
    Bindings are collected per-role over a ``CompositionResult`` (ADR-0019 D7),
    so with no role there is no composition and therefore no binding — refusing
    would be refusing on the absence of the very thing that would carry a gate.
    A role that IS set but does not resolve still refuses — by ``compose_to_arm``
    raising, rather than by the caller reading ``errors``.
    """  # comment-length: allow — the contrast with its neighbour IS the contract
    from .materialize import compose_to_arm

    if dsl == "re":
        # Empty hooks arm nothing. A plan that already carries hooks must not
        # read as "no gates" — there is no projection into CompositionResult.
        _asm, plan, _diagnostics = _candidate_plan(project_dir, role)
        if plan.hooks.runtime or plan.hooks.external:
            raise RuntimeError(
                f"candidate session {plan.identity!r} carries hooks this channel cannot arm"
            )
        return None

    asm, _cfg, effective, runtime_overlay, _spec = _project_context(project_dir, role)
    if not effective:
        return None
    return compose_to_arm(asm, effective, runtime_overlay=runtime_overlay)


# `session_skills_root_for_checks` was retired. It re-read
# `ProjectConfig.provider` to find the mirror, so a session launched with `-p`
# resolved against a surface it was not running. The root is now decided once at
# launch and carried on `SessionIdentity.skills_root` — there is no second
# lookup left to disagree.


def compose_for_carry(project_dir: Path, role: str | None = None, *, dsl: str = ""):
    """Fail-open compose for worktree-carry collection; a ``CompositionResult``
    or ``None``. Tracker-side callers route here — TEMP until this path is
    re-cut through the ``needs_worktree`` effect. An *exception* degrades to
    ``None`` with a WARN: carry trouble must never block worktree creation.

    ``result.errors`` is left to the caller, exactly as in ``compose_for_checks``
    above — ``wt_carry.collect_carry_for_role`` warns there and keeps whatever
    composed, because only it knows how many carry rows survived.
    """
    if dsl == "re":
        # Outside the fail-open try: swallowing this would drop the carry again.
        _asm, plan, _diagnostics = _candidate_plan(project_dir, role)
        if plan.hooks.runtime or plan.hooks.external:
            raise RuntimeError(
                f"candidate session {plan.identity!r} carries hooks this channel cannot arm"
            )
        return None
    try:
        asm, _cfg, effective, runtime_overlay, _spec = _project_context(project_dir, role)
        if not effective:
            return None
        from .materialize import compose_to_carry

        return compose_to_carry(asm, effective, runtime_overlay=runtime_overlay)
    except Exception as exc:  # noqa: BLE001 — never block create on carry collection
        logger.warning(
            "worktree carry: could not compose role %r: %s — dropping carry",
            role,
            exc,
        )
        return None


def startup_compose(payload):
    """Candidate startup asks the dispatcher the child will; -r reuses its result."""
    plan = payload.plan
    if plan is not None and plan.dsl == "re":
        role = payload.effective_role
        return lambda project_dir: compose_for_checks(project_dir, role, dsl="re")
    result = payload.result
    return lambda _project_dir: result


def _static_record(role: str, breakdown) -> dict:
    return {
        "role": role,
        "total_tokens": breakdown.total_tokens,
        # Skill bodies load on demand, not always-on. Split so the
        # reported "always-on" figure excludes them (they show separately).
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


def _static_cost_analyzer(project_dir: Path):
    """Finalize learns the role only at run time (from
    transcripts), so the static always-on cross-check stays a late-bound
    callable — composed here, threaded runner → finalize initial state."""

    def analyze(role: str) -> dict | None:
        from .costs import analyze_plan

        # The same plan the session was rendered from, so the cross-check prices
        # the composed role — overlays included — and not its declared tree.
        preview = build_plan_preview(project_dir, role=role, prefer_cwd=False)
        return _static_record(role, analyze_plan(preview.plan, exact=False))

    return analyze


def resolve_provider_for_help(
    provider_name: str | None, role_name: str | None, *, project_dir: Path | None = None
):
    """Best-effort provider resolution for CLI help (e.g., ai-hats --help).

    ``project_dir`` comes from the caller — this module receives the project,
    it never resolves one (R5); ``None`` means no project, so no role lookup.
    """
    from .surface_registry import get_surface

    if provider_name:
        try:
            return get_surface(provider_name)
        except Exception:  # silent-ok: best-effort provider resolution for --help
            return None

    if role_name and project_dir is not None:
        try:
            asm, cfg, effective_role, _runtime, _spec = _project_context(project_dir, role_name)
            eff = cfg.provider
            if eff:
                return get_surface(eff)
        except Exception:  # silent-ok: best-effort provider resolution for --help  # noqa: S110
            pass

    return None
