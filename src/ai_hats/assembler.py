"""Assembly engine — yaml-only role mutations + per-session compose.

The legacy backup / clean / copy_components / verify side-effects were
trimmed: with per-session compose, framework content
never lands in the canonical tree, so the heavy assembly cycle became
dead-work. ``set_role`` is now a session-bootstrap helper for runtime;
the CLI surface uses :meth:`Assembler.set_default_role` which mutates
only ``ai-hats.yaml``. ``Assembler.rollback`` and its backup helpers
were removed — git owns user recovery.
"""

from __future__ import annotations

import os
import logging
import shutil
import sys
from enum import Enum
from pathlib import Path

from ai_hats_core.layout import ProjectLayout

import yaml

from ai_hats_core import CompositionResult, atomic_write_bytes
from .composer import Composer
from .hooks_manager import HooksManager
from .materialize import (
    compose_to_heal,
    compose_to_install,
    compose_to_report,
    discover_user_rules,
)
from .provenance import ComponentLayer, classify_component_layer
from .resolver import LibraryResolver
from .models import (
    ComponentType,
    HarnessConfig,
    OverlayConfig,
    ProjectConfig,
    UserConfig,
)
from .paths import (
    AI_HATS_MANAGED_MARKER,
    builtin_library_hooks as _builtin_library_hooks,
    builtin_library_layers as _builtin_library_layers,
    claude_skills_dir,
)
from .paths.constants import PROJECT_CONFIG
from .placeholders import expand_path_placeholders
from .plugin_dir import (
    drop_legacy_claude_publish,
    drop_legacy_root_skills_mirrors,
    drop_legacy_skills_mirror,
)

from ai_hats_core.safe_delete import discard as _safe_discard
from ai_hats_core.safe_delete import replace as _safe_replace
from .surfaces import Surface
from .surface_registry import get_surface
from .constants import (
    AGENT_DIR,
    CANONICAL_DIR,
    CANONICAL_MANIFEST,
    GITIGNORE_FILE,
    LAUNCHER_CONTRACT,
    LAUNCHER_CONTRACT_FILE,
    USER_RULES_SUBDIR,
    PROVIDER_CLAUDE,
)

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .relocation import RelocationResult

logger = logging.getLogger(__name__)


def _ai_hats_owned_hook_basenames(project_dir: "Path | None" = None) -> frozenset[str]:
    """Return basenames of hooks the framework owns in ``library/hooks/``.

    Union of the project's ``library/hooks/.manifest`` (the only source that
    knows skill-declared hooks) and the shipped package-data
    guards, so neither a stale manifest nor a broken install can evict what
    the other still vouches for. ``project_dir=None`` / no manifest yields
    package data alone — the pre-v4 project the v4 partition exists for.

    Consumers treat everything NOT in this set as user-owned: the v4
    partition moves it to ``user-hooks/``, the healer drops its
    settings.json entry. Sourcing it from package data alone evicted every
    skill-declared hook while its wiring stayed.
    """
    names: set[str] = set()
    try:
        hooks = _builtin_library_hooks(project_dir)
        if hooks is not None:
            names |= {entry.name for entry in hooks.iterdir() if entry.is_file()}
    except OSError:
        pass
    # Guards moved from package data into the skills that declare
    # them. A pre-v4 project still has the old basenames on disk, so the
    # whitelist has to keep recognising them wherever the library now ships them.
    try:
        for layer in _builtin_library_layers(project_dir):
            names |= {
                script.name
                for script in layer.glob("skills/*/hooks/*")
                if script.is_file() and script.suffix in (".sh", ".py")
            }
    except OSError:
        pass
    return frozenset(names)


class Assembler:
    """Manages the lifecycle of role assembly in a project directory."""

    def __init__(
        self,
        project_dir: Path,
        library_paths: list[Path] | None = None,
        hooks: "HooksManager | None" = None,
        *,
        prefer_cwd: bool = False,
        cwd: Path | None = None,
    ) -> None:
        # Read-only callers ONLY: nothing is written on that path, so the
        # checkout you stand in cannot contaminate a target.
        # `cwd` names that checkout — told, not resolved three frames down.
        self.prefer_cwd = prefer_cwd
        self.cwd = cwd
        self.project_dir = project_dir
        self.agent_dir = project_dir / AGENT_DIR
        self.config_path = project_dir / PROJECT_CONFIG
        self.project_config = ProjectConfig.from_yaml(self.config_path)
        self.layout = ProjectLayout.compute(
            project_dir, os.environ, ai_hats_dir=self.project_config.ai_hats_dir
        )
        # Read-path net for a hand-edited ai-hats.yaml: the schema no longer
        # validates ``provider`` (the schema→providers link was severed).
        if self.project_config.provider:
            self._validate_provider(self.project_config.provider)

        # User-level customizations layer. Loaded lazily-eagerly here
        # so the global overlay applies to every composer invocation through
        # this assembler. Missing file → empty (silent default); malformed
        # raises UserConfigError up-front, before any composition runs.
        self.user_config = UserConfig.from_yaml(UserConfig.default_path())

        # Build library paths: built-in + project config + explicit
        self.library_paths = self._build_library_paths(library_paths or [])
        self.resolver = LibraryResolver(self.library_paths)
        self.composer = Composer(self.resolver)

        # Managed-hook materialize + drift-sync. Injectable for tests.
        self.hooks = (
            hooks
            if hooks is not None
            else HooksManager(
                self.layout,
                self.project_config,
                resolve_provider=get_surface,  # DI so the brick never imports providers
            )
        )

    def _build_library_paths(self, extra: list[Path]) -> list[Path]:
        """Build ordered library paths (earlier = lower priority).

        Built-in shipping: `core` (engine fundament) and `usage` (curated
        content), resolved from the `ai_hats_library` package. Override points
        (user-global, project-config, project-local) layer on top via last-wins.
        """
        from ai_hats.library_paths import build_library_paths
        from ai_hats.library_schema import check_library_schema
        from ai_hats.paths import builtin_library_root

        # Fail loud FIRST if the pinned library declares a format-schema newer
        # than this ai-hats understands (T18; built-in only).
        check_library_schema(
            builtin_library_root(self.project_dir, prefer_cwd=self.prefer_cwd, cwd=self.cwd)
        )
        return build_library_paths(
            self.project_dir,
            config_paths=self.project_config.library_paths,
            # Re-pointed to the worktree when composing inside one.
            local_libraries=self._worktree_local_libraries(),
            extra=extra,
            prefer_cwd=self.prefer_cwd,
            cwd=self.cwd,
        )

    def _worktree_local_libraries(self) -> Path | None:
        from ai_hats.library_paths import worktree_local_libraries

        return worktree_local_libraries(self.project_dir, self.cwd)

    def _cleanup_legacy_claude_publish(self) -> None:
        """Thin seam over the shared legacy sweeps: the generic
        unclaimed-marker sweeper runs the same procedures at bump; this path
        keeps them firing on every refresh as before."""
        drop_legacy_skills_mirror(self.project_dir)
        drop_legacy_claude_publish(self.project_dir)
        drop_legacy_root_skills_mirrors(self.project_dir)

    @staticmethod
    def _cleanup_obsolete_files(layout: ProjectLayout) -> list[str]:
        """Delete files retired by previous releases (moved from CLI).

        Each entry: (relative path, human reason). Idempotent — missing
        files are skipped silently.

        Sweeps stale ``.last_backup`` pointer files (and the
        ``/tmp/ai-hats-backup-*`` dirs they reference) left behind by the
        retired ``Assembler._backup()`` chain. Both the v3 legacy
        location (``.agent/.last_backup``) and the v4 location
        (``<ai_hats_dir>/.last_backup``) are swept so upgrades from any
        prior version land in a clean state.
        """
        project_dir = layout.root
        obsolete = [
            (".agent/backlog.md", "removed legacy backlog.md (unified into STATE.md)"),
        ]
        actions: list[str] = []
        for rel, reason in obsolete:
            target = project_dir / rel
            if not target.exists():
                continue
            _safe_discard(
                target,
                reason="obsolete-file",
                project_dir=project_dir,
            )
            actions.append(reason)

        # Sweep stale .last_backup pointer + referenced /tmp dir.
        resolved_project = project_dir.resolve()
        for backup_ref in (
            project_dir / ".agent" / ".last_backup",  # pre-v4 location
            layout.last_backup,  # v4 location
        ):
            if not backup_ref.exists():
                continue
            # Skip backup references outside project_dir
            try:
                if not backup_ref.resolve().is_relative_to(resolved_project):
                    continue
            except (OSError, ValueError):
                continue
            # Pointer-file form: text content names a /tmp backup dir
            # created by the retired _backup() helper, which used
            # ``tempfile.mkdtemp(prefix="ai-hats-backup-")``. Defensively
            # restrict cleanup to absolute paths whose basename carries
            # that prefix — a corrupt or hand-edited pointer cannot
            # redirect cleanup at the user's project tree. The /tmp
            # target lands in safe_delete's well-known-prefix
            # shortcut (_is_under_tmp), so it's hard-deleted directly
            # rather than copied into trash session.
            if backup_ref.is_file():
                try:
                    tmp_target = Path(backup_ref.read_text().strip())
                    if (
                        tmp_target.is_absolute()
                        and tmp_target.exists()
                        and tmp_target.name.startswith("ai-hats-backup-")
                    ):
                        try:
                            _safe_discard(
                                tmp_target,
                                reason="obsolete-backup-tmp",
                                project_dir=project_dir,
                            )
                        except OSError:
                            pass
                except (OSError, ValueError):
                    pass
                _safe_discard(
                    backup_ref,
                    reason="obsolete-backup-pointer",
                    project_dir=project_dir,
                )
            elif backup_ref.is_dir():
                try:
                    _safe_discard(
                        backup_ref,
                        reason="obsolete-backup-dir",
                        project_dir=project_dir,
                    )
                except OSError:
                    pass
            actions.append(f"swept stale {backup_ref.relative_to(project_dir)}")
        return actions

    def init(
        self,
        role: str | None = None,
        provider: str | None = None,
        task_prefix: str | None = None,
        ai_hats_dir: str | None = None,
        venv_path: str | None = None,
        manage_gitignore: bool | None = None,
        channel: str | None = None,
        harness_path: str | None = None,
    ) -> None:
        """Initialize project structure. Idempotent.

        Validates `role`, `provider`, `task_prefix`, and the workspace
        path overrides before touching disk — unknown values raise
        ValueError with a helpful message, and no files/dirs are created.
        Re-running init with a `task_prefix` that conflicts with the
        value already in `ai-hats.yaml` is rejected.

        Bootstrap-time-only knobs (wizard):
        - ``ai_hats_dir`` — relocate the framework directory before any
          dirs are created. Default is ``.agent/ai-hats``.
        - ``venv_path`` — point ai-hats at a user-owned venv instead of
          the managed default ``<ai_hats_dir>/.venv``. Written to yaml;
          the bash launcher reads it on next invocation.
        - ``manage_gitignore`` — opt out of the one-shot `.gitignore`
          entry by passing ``False``.
        """
        # Validate inputs BEFORE creating any filesystem artifacts.
        if provider is not None:
            from .surface_registry import PROVIDER_ALIASES

            provider = PROVIDER_ALIASES.get(provider, provider)
            self._validate_provider(provider)
        if role is not None:
            self._validate_role(role)
        if task_prefix is not None:
            task_prefix = ProjectConfig.validate_task_prefix(task_prefix)
            existing = self.project_config.task_prefix
            if self.config_path.exists() and existing and existing != task_prefix:
                raise ValueError(
                    f"task_prefix conflict: ai-hats.yaml has {existing!r}, "
                    f"init called with {task_prefix!r}. Edit the yaml manually "
                    f"if you really want to change it."
                )
        # Pydantic v2 field validators don't fire on direct attribute
        # assignment (no validate_assignment in _YamlModel) — normalize
        # path overrides eagerly so values written to yaml are canonical.
        from .paths import normalize_ai_hats_dir, normalize_venv_path

        if ai_hats_dir is not None:
            ai_hats_dir = normalize_ai_hats_dir(ai_hats_dir)
        if venv_path is not None:
            venv_path = normalize_venv_path(venv_path)

        # Collect path overrides as a delta; save_config applies them to a
        # fresh on-disk read AND refreshes the in-memory config.
        early_delta: dict[str, Any] = {}
        if ai_hats_dir is not None:
            existing_dir = self.project_config.ai_hats_dir
            if self.config_path.exists() and existing_dir != ai_hats_dir:
                raise ValueError(
                    f"ai_hats_dir conflict: ai-hats.yaml has {existing_dir!r}, "
                    f"init called with {ai_hats_dir!r}. Relocating an existing "
                    "framework directory is not automated — move the directory "
                    "manually and edit the yaml."
                )
            early_delta["ai_hats_dir"] = ai_hats_dir
        if venv_path is not None:
            if self.project_config.schema_version >= 5:
                from .processing.slots import write_local_venv

                write_local_venv(self.layout.base / "local.yaml", venv_path)
            else:
                early_delta["venv_path"] = venv_path
        if manage_gitignore is not None:
            early_delta["manage_gitignore"] = manage_gitignore

        # Persist path overrides NOW so subsequent path resolution
        # (runs_dir / tasks_dir) reads the new ai_hats_dir from yaml.
        if early_delta:
            # Surface must be set before the first save (yaml rejects none).
            # Requested value, else claude — the sole builtin (agy/cline are
            # out-of-tree, maybe uninstalled).
            if not self.config_path.exists() and not self.project_config.provider:
                early_delta["provider"] = provider or PROVIDER_CLAUDE
            self.save_config(**early_delta)

        # All framework roots live under
        # <ai_hats_dir>/. .agent/ itself is no longer populated by ai-hats.
        self.layout.sessions.runs.mkdir(parents=True, exist_ok=True)
        self.layout.tracker.tasks_dir.mkdir(parents=True, exist_ok=True)
        for subdir in (self.layout.library.rules, self.layout.library.skills):
            subdir.mkdir(parents=True, exist_ok=True)

        # Capture greenfield state BEFORE the ai-hats.yaml
        # save block below consumes ``config_path.exists()`` as a signal.
        # Used downstream for:
        #   - migration_step=latest seeding (greenfield only)
        #   - greenfield seed-invariant assertion before _refresh
        #   - skipping _run_v07_migration on greenfield (nothing to heal)
        greenfield = not self.config_path.exists()

        # Create/update ai-hats.yaml (delta-write)
        delta: dict[str, Any] = {}
        if greenfield:
            delta["provider"] = provider or PROVIDER_CLAUDE
            if role:
                delta["default_role"] = role
            # Greenfield projects start at the latest migration
            # step. No registry entry needs to run — the directory is fresh.
            from .migrations import latest_step

            delta["migration_step"] = latest_step()
        elif provider:
            delta["provider"] = provider
        if task_prefix is not None:
            delta["task_prefix"] = task_prefix
        if delta:
            self.save_config(**delta)

        # Seed harness.channel:local when the host ai-hats is editable,
        # so a fresh project heals editable-from-local, not the remote release.
        # Auto-detect is greenfield-only; an explicit --channel always applies.
        harness_seed = self._resolve_init_harness(channel, harness_path, greenfield)
        if harness_seed is not None:
            self.save_config(harness=harness_seed)

        # Create STATE.md
        state_md = self.layout.state_md
        state_md.parent.mkdir(parents=True, exist_ok=True)
        if not state_md.exists():
            state_md.write_text("# Task State\n\nNo active tasks.\n")

        # The CLAUDE.md heal is gone with the scaffold;
        # the legacy `.claude/` sweeps stay on the per-refresh path.
        self._cleanup_legacy_claude_publish()

        # Greenfield invariant — migration_step MUST be
        # seeded to latest BEFORE _refresh. Otherwise run_pending would
        # replay every migration on empty files
        # (``_strip_legacy_managed_block`` on a non-existent ``.gitignore``,
        # ``_migrate_layout_v4`` on absent directories). Cheap guard
        # against future refactors that might reorder the seed.
        # Explicit ``raise`` (not ``assert``) so the invariant holds
        # under ``python -O`` — assertions get stripped by the optimiser
        # and we'd lose this safety net silently in production.
        if greenfield:
            from .migrations import latest_step

            if self.project_config.migration_step != latest_step():
                raise RuntimeError(
                    "Greenfield init must seed migration_step "
                    "to latest BEFORE _refresh; otherwise registry replays "
                    "on empty files. Current value: "
                    f"{self.project_config.migration_step!r}, "
                    f"expected: {latest_step()!r}."
                )

        # Re-init on a v0.6 layout must heal BEFORE _refresh
        # fires the registry (run_pending step 6 = ``_migrate_layout_v4``
        # would otherwise run against a still-v0.6 tree). Defaults
        # (force=False, check_branches=False) match the previous auto-bump
        # behaviour from cli/assembly.py:245-259 (since removed).
        # User-edits trip ``AssemblyError`` with per-file guidance; user
        # re-runs with ``ai-hats self bump --migrate-force`` to override.
        # Greenfield: skip — nothing to migrate.
        if not greenfield:
            self._run_v07_migration(force=False, check_branches=False)

        # One-shot .gitignore entry. Idempotent; no managed block.
        if self.project_config.manage_gitignore:
            self._ensure_gitignore_entry()

        # Apply role to yaml first so _refresh sees the new default_role
        # (and the post-init session reads the right value). Compose result
        # is passed through to _refresh which installs role git hooks.
        #
        # Audit: on re-init WITHOUT CLI ``-r`` we still
        # compose for the effective role (``active_role`` falls back to
        # ``default_role``). The previous auto-bump path did this
        # implicitly via ``asm.bump()`` (which read
        # ``active_role or default_role``); without it, re-init on an
        # existing project with a saved role would silently SKIP
        # role-git-hooks re-installation — regression vs prior behaviour
        # whenever a user wipes ``.githooks/`` and re-runs ``self init``.
        if role:
            if self.project_config.schema_version >= 5:
                self.save_library_default(role)
            else:
                self.save_config(default_role=role)
        cfg = self.project_config
        from .processing.slots import machine_active, read_slots

        slots = read_slots(
            self.project_dir, cfg, [], active=machine_active(self.layout.base / "local.yaml")
        )
        effective_role = role or slots.active or slots.default or ""
        result: CompositionResult | None = None
        if effective_role and not any(tok in {"+", "-"} for tok in effective_role.split()):
            if self.resolver.resolve_role_config(effective_role) is not None:
                result = compose_to_install(self, effective_role)

        # Single entry-point for all heal/install work.
        # install_time=True → registry fires (gated by migration_step;
        # greenfield no-ops via the migration_step seed above).
        self._refresh(install_time=True, result=result)

    def _resolve_init_harness(
        self, channel: str | None, harness_path: str | None, greenfield: bool
    ) -> "HarnessConfig | None":
        """Harness to seed at init, or None to leave the config default (STABLE).

        Precedence: explicit ``--channel`` (always) → editable-source auto-detect
        (greenfield only). Re-init never clobbers an existing harness on auto.
        """
        from .models import Channel

        if channel is not None:
            ch = Channel(channel)
            path = harness_path
            if ch is Channel.LOCAL and path is None:
                path = self._detect_editable_src()
            return HarnessConfig(channel=ch, path=path)
        if not greenfield:
            return None
        src = self._detect_editable_src()
        return HarnessConfig(channel=Channel.LOCAL, path=src) if src else None

    def _detect_editable_src(self) -> str | None:
        """Absolute path of the editable ai-hats source, or None if not editable."""
        from .channel import detect_editable_source

        found = detect_editable_source()
        return None if found is None else found.path

    def _get_overlay(self, role_name: str) -> OverlayConfig | None:
        """Get the **project** overlay for a role, or ``None`` if absent/empty.

        Kept for code that still wants only the project layer (mostly
        introspection in CLI ``--show --project``). For composition use
        :meth:`_get_overlays`, which returns the layered list including
        the user-level customizations.
        """
        overlay = self.project_config.customizations.get(role_name)
        if overlay is None or overlay.is_empty:
            return None
        return overlay

    def _get_global_overlay(self, role_name: str) -> OverlayConfig | None:
        """Get the user-level overlay for a role, or ``None`` if absent/empty.

        Reads from ``~/.ai-hats/customizations.yaml`` (loaded at assembler
        construction time as ``self.user_config``).
        """
        return self.user_config.overlay_for(role_name)

    def _effective_traits(
        self, role_name: str, runtime_overlay: OverlayConfig | None = None
    ) -> list[str]:
        """Role's base traits with global-then-project-then-runtime overlay edits applied.

        One home for a walk `config status` and the audit snapshot both need —
        two copies would have to agree forever.
        """
        base_cfg = self.resolver.resolve_role_config(role_name)
        traits: list[str] = list(base_cfg.composition.traits) if base_cfg else []
        layers = [
            self._get_global_overlay(role_name),
            self._get_overlay(role_name),
            runtime_overlay,
        ]
        for layer in layers:
            if layer is None:
                continue
            for name in layer.remove_traits:
                if name in traits:
                    traits.remove(name)
            for name in layer.add_traits:
                if name not in traits:
                    traits.append(name)
        return traits

    def _get_overlays(self, role_name: str) -> list[OverlayConfig]:
        """Return the ordered list of overlay layers for a role.

        Order: ``[global, project]`` — global applied first, project
        applied last. ``compose`` runs ``_apply_overlay`` per layer in this
        order so project-level edits win on conflict, and each layer's own
        ``remove`` + ``add`` is honoured for in-layer reorder.

        Empty layers are omitted from the returned list so the composer
        never wastes work applying a no-op overlay.
        """
        layers: list[OverlayConfig] = []
        gl = self._get_global_overlay(role_name)
        if gl is not None:
            layers.append(gl)
        pr = self._get_overlay(role_name)
        if pr is not None:
            layers.append(pr)
        return layers

    def _classify_component_layer(self, path: Path | None) -> ComponentLayer:
        """Classify a resolved component directory path into a ComponentLayer enum."""
        return classify_component_layer(
            path,
            project_dir=self.project_dir,
            library_paths=self.library_paths,
            project_config_paths=self.project_config.library_paths,
        )

    def _get_overlay_provenance(
        self,
        role_name: str,
        *,
        result: CompositionResult | None = None,
        runtime_overlay: OverlayConfig | None = None,
    ) -> dict[str, dict[str, str]]:
        """Return a ``{component_type: {name: layer}}`` provenance map for a role.

        ``component_type`` ∈ ``{"traits", "rules", "skills"}``. ``layer`` ∈
        ``{"built-in", "global", "project", "runtime"}``. Used by ``config status`` to
        annotate the dependency tree with a source-tag per node.

        Walked in the same global-then-project-then-runtime order used by ``_get_overlays``
        so that a name added by global and re-added by project surfaces as
        ``project`` (last-wins), matching the composer's final state.

        ``result`` must be the composition OF ``role_name``.
        """
        provenance: dict[str, dict[str, str]] = {"traits": {}, "rules": {}, "skills": {}}

        # Seed path-based provenance for all components in the composed role.
        try:
            comp_res = result if result is not None else compose_to_report(self, role_name)
            for r in comp_res.rules:
                p = self.resolver.resolve_rule_dir(r.name)
                provenance["rules"][r.name] = self._classify_component_layer(p).value
            for s in comp_res.skills:
                p = self.resolver.resolve_skill_dir(s.name)
                provenance["skills"][s.name] = self._classify_component_layer(p).value
        except Exception as exc:
            # A partial failure leaves some components tagged and the rest not,
            # which `config status` renders as "role has no rules".
            logger.warning("provenance for role %r is incomplete: %r", role_name, exc)

        effective_traits = self._effective_traits(role_name, runtime_overlay=runtime_overlay)

        for trait_name in effective_traits:
            p = self.resolver.resolve(trait_name, ComponentType.TRAIT)
            if p is not None:  # silent-ok: synthetic/missing trait has no filesystem path
                provenance["traits"][trait_name] = self._classify_component_layer(p).value

        # Apply overlay-claim overrides in order: each `add` claims provenance, each `remove`
        # drops the entry so a later layer's add can re-claim it.
        layers_with_labels: list[tuple[OverlayConfig | None, str]] = [
            (self._get_global_overlay(role_name), ComponentLayer.GLOBAL.value),
            (self._get_overlay(role_name), ComponentLayer.PROJECT.value),
        ]
        if runtime_overlay is not None:
            layers_with_labels.append((runtime_overlay, ComponentLayer.RUNTIME.value))

        for layer, label in layers_with_labels:
            if layer is None:
                continue
            for name in layer.remove_traits:
                provenance["traits"].pop(name, None)
            for name in layer.remove_rules:
                provenance["rules"].pop(name, None)
            for name in layer.remove_skills:
                provenance["skills"].pop(name, None)
            for name in layer.add_traits:
                provenance["traits"][name] = label
            for name in layer.add_rules:
                provenance["rules"][name] = label
            for name in layer.add_skills:
                provenance["skills"][name] = label
        return provenance

    def set_default_provider(self, provider_name: str) -> str:
        """Persist an explicitly selected project default provider."""
        provider = get_surface(provider_name)
        if self.project_config.provider != provider.name:
            self.save_config(provider=provider.name)
        return provider.name

    def save_library_default(self, expression: str, *, provider: str | None = None) -> None:
        """Locked update of ``library.default`` (schema 5) in ``ai-hats.yaml``."""
        from .config.project import locked_update

        def _apply(cfg: ProjectConfig) -> None:
            raw_lib = cfg._extra.get("library")
            lib = dict(raw_lib) if isinstance(raw_lib, dict) else {}
            lib["default"] = expression
            cfg._extra["library"] = lib
            if provider is not None:
                cfg.provider = provider

        merged = locked_update(self.config_path, _apply)
        for name in type(merged).model_fields:
            setattr(self.project_config, name, getattr(merged, name))
        self.project_config._extra = merged._extra

    def set_default_role(
        self, role_name: str, provider_name: str | None = None
    ) -> CompositionResult:
        """CLI-surface: set the project's default role/expression in ``ai-hats.yaml``.

        On schema 5 (or expressions with ``+`` / ``-``), validates through flat
        composition and persists to ``library.default`` (schema 5) or
        ``default_role`` (schema 4). No materialization, backup, or hook-install
        side-effects happen here.
        """
        if provider_name is not None:
            self._validate_provider(provider_name)
        cfg = self.project_config
        new_provider = get_surface(provider_name).name if provider_name else cfg.provider

        has_ops = any(tok in {"+", "-"} for tok in role_name.split())
        if cfg.schema_version >= 5 or has_ops:
            from .composition_seam import _candidate_plan
            from .processing import ProcessingError

            try:
                _asm, plan, _diagnostics = _candidate_plan(
                    self.project_dir, role_name, prefer_cwd=self.prefer_cwd, cwd=self.cwd
                )
            except ProcessingError as exc:
                raise ValueError(str(exc)) from exc
            if cfg.schema_version >= 5:
                current_default = (
                    (cfg._extra.get("library") or {}).get("default")
                    if isinstance(cfg._extra.get("library"), dict)
                    else None
                )
                if current_default != role_name or cfg.provider != new_provider:
                    self.save_library_default(role_name, provider=new_provider)
            elif cfg.default_role != role_name or cfg.provider != new_provider:
                self.save_config(default_role=role_name, provider=new_provider)
            return self._plan_as_summary(plan)

        self._validate_role(role_name)
        # Dry-run compose to surface unknown components before yaml write.
        result = compose_to_install(self, role_name)

        if cfg.default_role == role_name and cfg.provider == new_provider:
            return result  # idempotent no-op

        self.save_config(default_role=role_name, provider=new_provider)
        return result

    @staticmethod
    def _plan_as_summary(plan) -> CompositionResult:
        """Lightweight CompositionResult view over a flat plan for CLI summaries."""
        from ai_hats_core import ComponentKind, ResolvedComponent

        rules = [
            ResolvedComponent(
                name=m.name.removeprefix("rules::"),
                component_type=ComponentKind.RULE,
                source_path=Path("."),
                injection=m.text or "",
            )
            for block in plan.prompt.blocks
            for m in block.members
            if m.name and m.name.startswith("rules::")
        ]
        skills = [
            ResolvedComponent(
                name=s.name.removeprefix("skills::"),
                component_type=ComponentKind.SKILL,
                source_path=s.path,
                injection=s.document or "",
            )
            for s in plan.skills
        ]
        injections = [
            m.text
            for block in plan.prompt.blocks
            if block.name not in {"RULES", "PRIORITIES"}
            for m in block.members
            if m.text
        ]
        return CompositionResult(
            name=plan.identity,
            priorities=[],
            rules=rules,
            skills=skills,
            injections=injections,
            errors=[],
        )

    def set_role(
        self,
        role_name: str,
        provider_name: str | None = None,
        *,
        warnings_sink: list[str] | None = None,
        result: CompositionResult | None = None,
    ) -> CompositionResult:
        """Materialize one runtime selection. Persists ``active_role`` only.

        First HITL session, or the selected provider differs from the persisted
        default. Not the CLI surface — :meth:`set_default_role`. Unknown role
        or provider fails before any side effect.
        """
        # Validate before doing any work so we fail fast with a clear message.
        self._validate_role(role_name)
        if provider_name is not None:
            self._validate_provider(provider_name)

        provider = get_surface(provider_name or self.project_config.provider)
        # Single derivation point — used for hooks install
        # AND build_system_prompt for Agy scaffold-less branch (below).
        # The caller's composition OF role_name, when it has one.
        result = result if result is not None else compose_to_install(self, role_name)

        # Sweeps the registry cannot cover — a first session may
        # predate any bump. Idempotent.
        self._cleanup_legacy_claude_publish()

        # Single entry-point. install_time=False → skip registry
        # (migrations replay only via init/do_bump). _refresh handles
        # write_canonical and the HooksManager's git hooks. Diagnostics are NOT
        # called from here — runtime auto-trigger stays silent.
        self._refresh(install_time=False, result=result, warnings_sink=warnings_sink)

        # Surface inline system prompt. Agy writes ./GEMINI.md; Claude and
        # Cline deliver theirs per-session (ADR-0018) and no-op here.
        prompt_content = provider.build_system_prompt(result)
        prompt_content = expand_path_placeholders(prompt_content, self.layout)
        provider.update_system_prompt(self.layout, prompt_content)

        self.save_config(active_role=role_name)

        return result

    def status(self) -> dict:
        """Get current status: role, dependency tree, health.

        Surfaces both ``default_role`` (``library.default`` on schema 5) and
        ``active_role`` (``local.yaml:active`` on schema 5). The composite
        ``role`` field resolves the effective role/expression the next session
        would use, mirroring runtime resolution order.
        """
        from .processing.slots import machine_active, read_slots

        cfg = self.project_config
        slots = read_slots(
            self.project_dir, cfg, [], active=machine_active(self.layout.base / "local.yaml")
        )
        default_role = slots.default or ""
        active_role = slots.active or ""
        effective_role = active_role or default_role
        status = {
            "role": effective_role,
            "default_role": default_role,
            "active_role": active_role,
            "provider": cfg.provider,
            "project_dir": str(self.project_dir),
            "library_paths": [str(p) for p in self.library_paths],
            "health": {},
            "tree": None,
        }

        if effective_role:
            has_ops = any(tok in {"+", "-"} for tok in effective_role.split())
            if cfg.schema_version >= 5 or has_ops or (not cfg.active_role and not cfg.default_role):
                from .composition_seam import _candidate_plan
                from .processing import ProcessingError

                try:
                    _asm, plan, diagnostics = _candidate_plan(
                        self.project_dir,
                        effective_role,
                        prefer_cwd=self.prefer_cwd,
                        cwd=self.cwd,
                    )
                except ProcessingError as exc:
                    status["health"] = self._check_health(None)
                    status["errors"] = [str(exc)]
                    return status
                status["tree"] = self._build_tree_from_plan(plan)
                status["health"] = self._check_health(None)
                status["errors"] = [d.text for d in diagnostics if d.level.value == "error"]
                return status
            result = compose_to_report(self, effective_role)
            status["tree"] = self._build_tree(result)
            status["health"] = self._check_health(result)
            status["errors"] = [str(e) for e in result.errors]

        return status

    def _build_tree_from_plan(self, plan) -> dict:
        """Build a dependency tree representation from a flat ``CompositionPlan``."""
        import re

        priorities: list[str] = []
        rules: list[str] = []
        injections_count = 0
        for block in plan.prompt.blocks:
            if block.name == "PRIORITIES":
                for member in block.members:
                    for line in (member.text or "").splitlines():
                        cleaned = re.sub(r"^\s*\d+\.\s*", "", line).strip()
                        if cleaned:
                            priorities.append(cleaned)
            elif block.name == "RULES":
                for member in block.members:
                    if member.name:
                        rules.append(member.name.removeprefix("rules::"))
            else:
                injections_count += sum(1 for member in block.members if member.text)
        skills = [skill.name.removeprefix("skills::") for skill in plan.skills]
        provenance: dict[str, dict[str, str]] = {"traits": {}, "rules": {}, "skills": {}}
        for skill in plan.skills:
            provenance["skills"][skill.name.removeprefix("skills::")] = (
                self._classify_component_layer(skill.path).value
            )
        for artifact in plan.library:
            rel = artifact.relpath
            if rel.startswith("rules/") and rel.endswith(".md"):
                rule_name = rel.removeprefix("rules/").removesuffix(".md").replace("/", "::")
                provenance["rules"][rule_name] = self._classify_component_layer(
                    artifact.source
                ).value
        return {
            "name": plan.identity,
            "priorities": priorities,
            "traits": [],
            "rules": rules,
            "skills": skills,
            "injections_count": injections_count,
            "provenance": provenance,
        }

    def _refresh(
        self,
        *,
        install_time: bool,
        result: CompositionResult | None,
        warnings_sink: list[str] | None = None,
    ) -> None:
        """Single idempotent entry-point for on-disk state pull-up.

        One method, called from every public entry-point that brings the project
        tree to a consistent shape.

        Parameters:
            install_time: ``True`` for ``init`` / ``do_bump`` — runs the
                migration registry (``migrations.run_pending``). ``False`` for
                ``set_role`` (runtime bootstrap) — migrations already replayed
                via init or a prior bump.
            result: composition for the active role, or ``None`` (legacy
                bare-bump / init without ``-r``). When provided AND ``.git/``
                exists, role-specific git hooks are installed.

        Concurrency: per the migrations.py migration contract, under N parallel
        ``init`` / ``set_role`` / ``bump`` processes every method invoked here
        MUST be idempotent. The registry guarantees at-most-once across
        sequential invocations; concurrent ones may replay one step per process.

        Diagnostics (``_warn_orphan_*`` / ``_note_empty_*``) are NOT part of
        refresh — they live in :meth:`_run_diagnostics`, firing only on
        user-initiated paths (per-session orphan spam = bad UX).
        """
        # 1. Migration registry — install_time only.
        if install_time:
            from .migrations import run_pending

            run_pending(self)

        # 1b. Unclaimed-marker sweep — install_time only: dead
        # mechanisms' leftovers reclaimed on init/bump, never on set_role.
        if install_time:
            self._sweep_unclaimed_markers()

        # 2. Heal — always.
        self.write_canonical()

        # 3. Managed hooks — provider settings.json wiring + the three surfaces,
        # delegated to the HooksManager facade. The.git guard lives
        # inside materialize(), so non-git project dirs skip git hooks silently.
        # All idempotent and REQUIRED on set_role first-session bootstrap.
        self.hooks.materialize(result, warnings_sink=warnings_sink)

    def _sweep_unclaimed_markers(self) -> None:
        """Thin seam onto :func:`sweeper.run_unclaimed_sweep`."""
        from . import sweeper

        sweeper.run_unclaimed_sweep(
            self.project_dir, binary_behind=self.hooks.binary_behind_source()
        )

    def _run_diagnostics(self) -> None:
        """Surface state-condition diagnostics on user-initiated paths only.

        Conditional-print methods — emit only when the underlying state
        is true (orphan exists / ``.agent/`` is bare). Called from:

        - ``do_bump`` (cli) after ``_refresh`` — user explicitly asked
          for maintenance; expects a report.
        - ``cli/assembly.py self_init`` after ``_refresh`` IFF re-init
          existing project — user explicitly re-ran, wants the state.
        - ``cli/maintenance.py`` self-update path — same as do_bump.

        NOT called from:

        - :meth:`set_role` — runtime auto-trigger; must be silent
          (orphan-warning every session = bad UX).
        - Greenfield ``init`` — nothing to diagnose on a fresh project.
        """
        self._warn_orphan_user_level_managed_skills()
        if self.project_config.provider:
            provider = get_surface(self.project_config.provider)
            self._warn_leaked_user_global_project_hooks(provider)
        self._note_empty_legacy_agent_dir()
        self._warn_leftover_hook_sidecars()
        self._check_venv_consistency()

    def _note_empty_legacy_agent_dir(self) -> None:
        """Print a NOTE if `.agent/` only holds the managed `ai-hats/`.

        After the v4 layout migration, every legacy artefact has moved under
        `<ai_hats_dir>/`. The wrapper directory `.agent/` (which holds the
        canonical layered context at `.agent/ai-hats/`) may otherwise be
        empty for users running the default layout. The note tells the user
        the legacy top-level dirs are gone and they can delete anything left
        over manually — we never rm it automatically.
        """
        if not self.agent_dir.is_dir():
            return
        entries = {p.name for p in self.agent_dir.iterdir()}
        # Only emit when `.agent/` is a pure ai-hats wrapper (i.e. nothing
        # else lives there). In the default layout `ai-hats/` itself sits
        # inside; with a custom ai_hats_dir outside .agent/, this branch
        # detects a fully empty `.agent/`.
        if entries and entries != {"ai-hats"}:
            return
        # Print on stderr so it doesn't pollute scripted JSON output. The
        # message is informational — never an error.

        print(
            "[Warning] ⚠️  .agent/ holds only the managed ai-hats/ namespace; "
            "legacy top-level artefacts (rules/, skills/, hooks/, backlog/, "
            "STATE.md, ...) have migrated to <ai_hats_dir>/. If nothing "
            "else of yours lives in .agent/, the wrapper is no longer "
            "required — ai-hats will not remove it automatically.",
            file=sys.stderr,
        )

    def _migrate_layout_v4(self) -> None:
        """v4-layout migration step (logic in migrations.py)."""
        from . import migrations

        migrations.migrate_layout_v4(self)

    def _migrate_layout_v4_library(self) -> None:
        """v4-layout migration step (logic in migrations.py)."""
        from . import migrations

        migrations.migrate_layout_v4_library(self)

    def _migrate_layout_v4_hooks_partition(self) -> None:
        """v4-layout migration step (logic in migrations.py)."""
        from . import migrations

        migrations.migrate_layout_v4_hooks_partition(self)

    def _safe_discard_with_warn(self, path: Path, *, reason: str) -> None:
        """Wrap :func:`_safe_discard` with a stderr WARN on failure.

        On a read-only filesystem (some CI gates)
        ``_safe_discard`` fails silently, leaving the caller's flow
        in partial-state limbo. The WARN ensures the user sees the
        problem instead of triaging mysterious downstream errors.
        """
        try:
            _safe_discard(
                path,
                reason=reason,
                project_dir=self.project_dir,
            )
        except OSError as e:
            try:
                rel = path.relative_to(self.project_dir).as_posix()
            except ValueError:
                rel = str(path)
            print(
                f"[ai-hats] WARN: {reason}: could not safe-discard {rel}: {e}",
                file=sys.stderr,
            )

    def _ai_hats_owned_hook_basenames(self) -> frozenset[str]:
        """Hook basenames the framework owns in THIS project's ``library/hooks/``.

        Project-scoped (was a static reading package data
        only, which classified every skill-declared hook as user-owned).
        """
        return _ai_hats_owned_hook_basenames(self.project_dir)

    def _migrate_layout_v4_tracker(self) -> None:
        """v4-layout migration step (logic in migrations.py)."""
        from . import migrations

        migrations.migrate_layout_v4_tracker(self)

    def _migrate_layout_v4_sessions(self) -> None:
        """v4-layout migration step (logic in migrations.py)."""
        from . import migrations

        migrations.migrate_layout_v4_sessions(self)

    def _idempotent_move(self, old_abs: Path, new_abs: Path) -> None:
        """Move `old_abs` to `new_abs`, merging into existing dirs when needed.

        - new_abs missing → simple shutil.move (parent created).
        - new_abs is a dir → copy items missing on the new side, then drop old.
        - new_abs is a file → assume already migrated; remove the stale source.

        Collision-side drops (old beats new) route through
        safe_delete so the loser side is recoverable from trash.
        Converted from ``@staticmethod`` because trash recording wants
        ``self.project_dir`` for relpath preservation.
        """
        if not old_abs.exists():
            return
        new_abs.parent.mkdir(parents=True, exist_ok=True)
        if not new_abs.exists():
            shutil.move(str(old_abs), str(new_abs))
            return
        if old_abs.is_dir() and new_abs.is_dir():
            for entry in old_abs.iterdir():
                target = new_abs / entry.name
                if target.exists():
                    continue
                shutil.move(str(entry), str(target))
            # New side wins on collisions: drop the rest of old to keep
            # the migration deterministic. Best-effort — concurrent
            # cleanup or read-only entry is benign.
            try:
                _safe_discard(
                    old_abs,
                    reason="move-collision",
                    project_dir=self.project_dir,
                )
            except OSError:
                pass
            return
        # File-vs-file or type mismatch: trust new, drop old.
        try:
            _safe_discard(
                old_abs,
                reason="move-collision",
                project_dir=self.project_dir,
            )
        except OSError:
            pass

    # -- Internal methods --

    def _validate_role(self, role_name: str) -> None:
        """Raise ValueError if `role_name` is not resolvable in library paths."""
        if self.project_config.schema_version >= 5 or any(
            tok in {"+", "-"} for tok in role_name.split()
        ):
            from .composition_seam import _candidate_plan
            from .processing import ProcessingError

            try:
                _candidate_plan(
                    self.project_dir, role_name, prefer_cwd=self.prefer_cwd, cwd=self.cwd
                )
            except ProcessingError as exc:
                raise ValueError(str(exc)) from exc
            return
        if self.resolver.resolve_role_config(role_name) is not None:
            return
        available = self.resolver.list_components(ComponentType.ROLE)
        hint = ", ".join(available) if available else "(none found in library paths)"
        raise ValueError(f"Role '{role_name}' not found. Available roles: {hint}")

    @staticmethod
    def _validate_provider(provider_name: str) -> None:
        """Raise ValueError if `provider_name` is not a registered or known provider.

        Lookup only: ai-hats used to try to install an uninstalled surface here
        before refusing — that bypass is closed.
        """
        from .surface_registry import PROVIDER_ALIASES, is_surface_installed, surface_names

        canonical = PROVIDER_ALIASES.get(provider_name, provider_name)
        if is_surface_installed(canonical):
            return

        available = sorted(surface_names())
        raise ValueError(f"Unknown provider: {provider_name}. Available: {available}.")

    def _build_tree(self, result: CompositionResult) -> dict:
        """Build a dependency tree representation.

        Includes a ``provenance`` map ``{traits|rules|skills:
        {name: "built-in"|"global"|"project"}}`` so ``config status`` can
        annotate each node with which layer contributed it. The traits
        list is also surfaced here (it doesn't otherwise appear in the
        tree — composer flattens traits into rules/skills/injections).
        """
        provenance = self._get_overlay_provenance(result.name, result=result)
        # Trait-level visibility is what `config status` cares about; the
        # composer already flattened overlay edits out of the composition lists.
        effective_traits = self._effective_traits(result.name)
        return {
            "name": result.name,
            "priorities": result.priorities,
            "traits": effective_traits,
            "rules": [r.name for r in result.rules],
            "skills": [s.name for s in result.skills],
            "injections_count": len(result.injections),
            "provenance": provenance,
        }

    def _check_health(self, result: CompositionResult) -> dict[str, str]:
        """Check artefacts on disk — namely the provider system prompt if the
        configured provider manages one.

        Rules/skills/hooks are composed in memory per session,
        so there is nothing else to probe.
        """
        del result  # composition is checked in-memory via composer.compose
        health: dict[str, str] = {}
        try:
            provider = get_surface(self.project_config.provider)
            prompt_path = provider.system_prompt_path(self.layout)
        except Exception as exc:
            # An unresolvable provider used to drop the key entirely, so the
            # report read as "nothing to check" — the one failure this check
            # exists to catch.
            logger.warning(
                "health: provider %r did not resolve: %r", self.project_config.provider, exc
            )
            health["system_prompt"] = HealthStatus.UNKNOWN
            return health

        if prompt_path is not None:
            health["system_prompt"] = (
                HealthStatus.OK if prompt_path.exists() else HealthStatus.MISSING
            )
        return health

    def user_rules(self) -> tuple[Path, ...]:
        """Project-authored rule files for this project.

        Owned here, not in the compose facade, so ``compose_for_role`` stays
        free of filesystem work and a mocked Assembler cannot drag path
        resolution into a unit test.
        """
        return discover_user_rules(self.layout)

    # ----- Canonical layered layer -----

    @property
    def _canonical_dir(self) -> Path:
        return self.agent_dir / CANONICAL_DIR

    def write_canonical(self) -> None:
        """Prepare the canonical tree under .agent/ai-hats/ — no framework
        artefact is emitted, only the ``user-rules/`` landing zone.

        Project-authored rules reach the agent through the composed prompt's
        ``## USER RULES`` section; the ``imports.md`` aggregator written here
        previously had no reader once the root ``CLAUDE.md`` scaffold that
        imported it was dropped. Anything a prior layout left
        behind is swept below, ``user-rules/`` excepted.
        """
        canonical = self._canonical_dir
        canonical.mkdir(parents=True, exist_ok=True)
        (canonical / USER_RULES_SUBDIR).mkdir(exist_ok=True)

        # Sweeps the v0.6 framework files (priorities/role/traits/rules/
        # skills_index) and imports.md.
        new_paths: set[str] = set()
        previous = self._read_canonical_manifest(canonical / CANONICAL_MANIFEST)
        for stale in previous - new_paths:
            if stale.startswith(f"{USER_RULES_SUBDIR}/") or stale == USER_RULES_SUBDIR:
                continue
            target = canonical / stale
            _safe_discard(
                target,
                reason="canonical-stale",
                project_dir=self.project_dir,
            )
            # Best-effort cleanup of empty parent dirs (stop at canonical root)
            parent = target.parent
            while parent != canonical and parent.is_dir():
                try:
                    parent.rmdir()  # safe-delete: ok empty-dir
                except OSError:
                    break
                parent = parent.parent

        self._write_canonical_manifest(canonical / CANONICAL_MANIFEST, sorted(new_paths))

        # The bash launcher fails before any interpreter runs when the
        # venv is missing, so the contract it must match is left here for it to read.
        # Untracked by the manifest, like versions/ and library/ beside it.
        self._atomic_write_if_changed(
            canonical / LAUNCHER_CONTRACT_FILE, f"{LAUNCHER_CONTRACT}\n".encode()
        )

    @staticmethod
    def _atomic_write_if_changed(path: Path, content: bytes) -> bool:
        """Write `content` to `path` only if it would change. Returns True on write."""
        if path.exists() and path.read_bytes() == content:
            return False
        atomic_write_bytes(path, content)  # Canonical atomic write
        return True

    def _run_v07_migration(self, *, force: bool, check_branches: bool) -> None:
        """Inline v0.6 → v0.7 migration. Called from ``bump()``.

        Replaces the naive ``_refuse_on_v06_layout`` gate with a
        real diff-against-baseline classifier from
        :mod:`ai_hats.migration_v07`.

        Behaviour:

        * **Safe-to-delete findings** (bytes match composition baseline) are
          swept inline — no commit, no user prompt. ``self update`` heals
          v0.6 layouts transparently for the common case.
        * **User-edit findings** raise ``AssemblyError`` with per-file
          guidance pointing at the v0.7 home (``user-rules/`` or
          ``library/usage/...``). Same surface as the old ``migrate-v07``
          refusal — relocated, not re-engineered.
        * **--migrate-force** (``force=True``) bypasses the refusal,
          overwrites with one stderr ``WARN`` line per file.
        * **--check-branches** (``check_branches=True``) runs a local-branch
          scanner and emits stderr ``WARN`` lines if any branch modifies a
          path we're about to delete. Best-effort: never blocks.

        No-op on already-migrated projects (``has_work=False``) — idempotent.
        """
        from .migration_v07 import (
            check_branches_modify_paths,
            empty_composition,
            execute_deletions,
            plan_migration,
            render_user_edits_refusal,
        )

        cfg = self.project_config
        effective_role = cfg.active_role or cfg.default_role
        if effective_role:
            try:
                composition = compose_to_heal(self, effective_role)
                source_lookup = self._build_v07_tier2_source_lookup(composition)
            except Exception:  # noqa: BLE001 — defensive fallback for compose failure
                composition = empty_composition()
                source_lookup = {}
        else:
            composition = empty_composition()
            source_lookup = {}
        hook_source_dirs = self._collect_v07_hook_source_dirs()

        report = plan_migration(
            self._canonical_dir,
            composition,
            source_lookup,
            layout=self.layout,
            tier2_hook_source_dirs=hook_source_dirs,
        )

        # Trigger contract: only run the inline migration when
        # Tier-1 canonical files are present on disk (priorities/role/
        # traits/rules/skills_index). Those are framework-owned files that
        # CANNOT legitimately exist on a v0.7 project — their presence is
        # the strong v0.6 signal.
        #
        # Without this gate, every bump on a v0.7 project that happens to
        # have a user-authored flat hook under ``library/hooks/<x>.sh``
        # (a legitimate v0.7 use case) would refuse — Tier-2 findings
        # alone do not justify a migration. They are only swept when we
        # already know the project is v0.6.
        has_tier1 = any(f.tier == 1 for f in report.findings)
        if not has_tier1:
            return

        if check_branches and report.paths_to_delete:
            warns = check_branches_modify_paths(self.project_dir, report.paths_to_delete)
            if warns:
                print(
                    "WARN: local branches modify v0.7-migration paths slated for deletion:",
                    file=sys.stderr,
                )
                for branch, paths in warns:
                    print(f"  {branch}", file=sys.stderr)
                    for p in paths:
                        print(f"    {p}", file=sys.stderr)
                print(
                    "  Merge / cherry-pick first or those edits will be lost.",
                    file=sys.stderr,
                )

        if report.user_edits and not force:
            raise AssemblyError(render_user_edits_refusal(report.user_edits, self.project_dir))

        if force and report.user_edits:
            for f in report.user_edits:
                try:
                    rel = f.path.relative_to(self.project_dir)
                except ValueError:
                    rel = f.path
                print(
                    f"WARN: v07-migrate: overwriting {rel} (user edit detected)",
                    file=sys.stderr,
                )

        execute_deletions(report, self._canonical_dir, project_dir=self.project_dir)

    def _collect_v07_hook_source_dirs(self) -> list[Path]:
        """Return library hook root dirs from every layer of ``self.library_paths``.

        A v0.6 ``library/hooks/<basename>`` flat-file finding is
        classified as safe-to-delete when its bytes match a source library hook
        of the same basename. Scanning all library layers in order avoids the
        user having to point at a particular one.
        """
        out: list[Path] = []
        for lib in self.library_paths:
            hooks_root = Path(lib) / "hooks"
            if hooks_root.is_dir():
                out.append(hooks_root)
        return out

    def _build_v07_tier2_source_lookup(self, comp: CompositionResult) -> dict[str, Path]:
        """Map mirror-dir name → source root for every rule/skill in ``comp``.

        Used by :func:`ai_hats.migration_v07.plan_migration` so Tier-2 dirs
        whose source we can locate get a diff baseline (safe-to-delete when
        content matches).

        Consumes the composition already computed by the sole
        caller (:meth:`_run_v07_migration`) instead of recomposing the same
        role — the two composes ran back-to-back on identical state, so they
        were guaranteed equal. The caller's ``try/except`` maps a compose
        failure to an empty ``composition`` + empty lookup.
        """
        from .models import resolve_namespace

        resolver = self.composer.resolver
        out: dict[str, Path] = {}
        for r in comp.rules:
            src = resolver.resolve_rule_dir(r.name)
            if src is not None:
                # Mirror-dir name on disk uses fs-namespace form (`a::b` → `a/b`),
                # but the directory baseline match uses the mirror's own basename
                # which is the leaf name. Index both for safety.
                out[r.name] = src
                out[resolve_namespace(r.name).rsplit("/", 1)[-1]] = src
        for s in comp.skills:
            src = resolver.resolve_skill_dir(s.name)
            if src is not None:
                out[s.name] = src
                out[resolve_namespace(s.name).rsplit("/", 1)[-1]] = src
        return out

    def _normalize_yaml(self) -> None:
        """Persist in-memory yaml healing to disk.

        ``ProjectConfig.from_yaml`` strips deprecated fields
        (``imports_order``) and heals ``default_role := active_role``
        in memory only — by design, so read-only commands like ``task
        show`` or ``status`` never surprise the user with a yaml
        rewrite. The cost is that the WARN fires on EVERY load until
        something explicitly persists. ``bump()`` (also the
        target of the ``self update`` auto-bump chain) now persists
        the heal once, so the WARN doesn't re-fire forever.

        Drift detection peeks at the raw yaml dict (pre-load shape) and
        compares to the in-memory ``self.project_config``:

        * Deprecated key present in raw → strip is pending.
        * Raw ``default_role`` empty while in-memory non-empty → heal
          was applied and needs persisting.

        Idempotent: no-op on already-normalized yaml.
        """
        if not self.config_path.exists():
            return
        try:
            raw = yaml.safe_load(self.config_path.read_text()) or {}
        except yaml.YAMLError:
            # Broken yaml — the next load surfaces the error loudly; we
            # don't try to "fix" what we can't parse.
            return
        from .models import _DEPRECATED_PROJECT_FIELDS

        has_deprecated = any(k in raw for k in _DEPRECATED_PROJECT_FIELDS)
        raw_default = raw.get("default_role") or ""
        heal_pending = bool(self.project_config.default_role) and not raw_default
        if has_deprecated or heal_pending:
            heal: dict[str, Any] = (
                {"default_role": self.project_config.default_role} if heal_pending else {}
            )
            self.save_config(**heal)

    def save_config(self, **fields: Any) -> None:
        """Locked delta-write of ai-hats.yaml; refreshes the in-memory config.

        Pass ONLY the fields this operation changes — the on-disk state is
        re-read under the lock, so concurrent writers' fields survive.
        """
        from .config.project import locked_update

        def _apply(cfg: ProjectConfig) -> None:
            for name, value in fields.items():
                setattr(cfg, name, value)

        merged = locked_update(self.config_path, _apply)
        # In-place refresh: callers alias project_config (e.g. the migration
        # runner) — replacing the object would strand their mutations.
        for name in type(merged).model_fields:
            setattr(self.project_config, name, getattr(merged, name))
        self.project_config._extra = merged._extra

    def _persist_migration_step(self, step: int) -> None:
        """Persist ``ProjectConfig.migration_step`` to disk after
        each successful registry entry.

        Called by ``migrations.run_pending`` between entries so a partial
        failure (entry N raises) leaves yaml at ``migration_step = N-1``;
        the next ``bump`` resumes from entry N.

        The in-memory config has already been mutated by the runner — this
        helper just writes the whole config back through the standard
        ``ProjectConfig.save`` path so other persisted fields stay
        consistent. No-op if ``ai-hats.yaml`` does not exist (pre-init).
        """
        if not self.config_path.exists():
            return
        # Sanity: only persist when the in-memory value already reflects
        # the requested step. Catches a programmer error if the runner
        # contract ever drifts.
        if self.project_config.migration_step != step:  # pragma: no cover
            raise AssertionError(
                f"_persist_migration_step({step}) called while in-memory "
                f"config has migration_step={self.project_config.migration_step}"
            )
        self.save_config(migration_step=step)

    @staticmethod
    def _read_canonical_manifest(path: Path) -> set[str]:
        if not path.exists():
            return set()
        out: set[str] = set()
        for line in path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                out.add(line)
        return out

    @staticmethod
    def _write_canonical_manifest(path: Path, names: list[str]) -> None:
        body = "# ai-hats canonical layer manifest. Do not edit.\n"
        if names:
            body += "\n".join(names) + "\n"
        Assembler._atomic_write_if_changed(path, body.encode())

    # -----.gitignore management -----

    def _ensure_gitignore_entry(self) -> None:
        """Ensure <ai_hats_dir>/ is gitignored (logic in relocation.py)."""
        from . import relocation

        relocation.ensure_gitignore_entry(self.project_dir, self.project_config.ai_hats_dir)

    def _strip_legacy_managed_block(self) -> bool:
        """One-shot: remove the legacy `# AI-HATS:START..END` block from `.gitignore`.

        Returns ``True`` when the file was modified.

        The switch to a single static line (``<ai_hats_dir>/``) written once
        at ``init`` time replaced the dynamic managed-block generator, but
        did NOT include a one-shot cleanup for projects that already had the
        block written by the old generator. Result: every project that ran
        ``ai-hats self init`` before that switch still carries 50-90 stale
        per-component lines like ``.agent/ai-hats/library/skills/X/``,
        ``.agent/ai-hats/rules/Y.md``, ``.agent/ai-hats/traits/Z.md``.

        After the v0.7 per-session compose, most of those files no
        longer exist on disk, so the block is doubly stale: the bare
        ``.agent/`` line already covers the subtree, AND the per-file
        entries point at vanished paths.

        Safe whole-block strip: the block was always machine-generated;
        the ``START`` marker explicitly says "managed by ai-hats, do not
        edit". No ``--force`` flag — if a user did edit lines inside, they
        contradicted the explicit contract.

        Called from ``bump()`` so existing users pick up the sweep on the
        next ``ai-hats self bump`` / ``self update`` (same delivery pattern
        as ``_normalize_yaml`` and the v0.7 layout sweep).
        Skipped when ``manage_gitignore = False`` — opted-out projects own
        the whole file.
        """
        if not self.project_config.manage_gitignore:
            return False
        gitignore = self.project_dir / GITIGNORE_FILE
        if not gitignore.exists():
            return False

        text = gitignore.read_text()
        start_marker = "# AI-HATS:START"
        end_marker = "# AI-HATS:END"
        has_start = start_marker in text
        has_end = end_marker in text
        if not has_start and not has_end:
            return False  # common case — block was never written
        if has_start and not has_end:
            # Corrupted: START opened but never closed. Refuse to mangle
            # what might be user content past the opener. Silent no-op —
            # the .gitignore won't sweep, but nothing breaks either; user
            # can fix the marker by hand and re-run.
            return False
        if has_end and not has_start:
            return False  # unrelated line that happens to contain the END text

        lines = text.splitlines(keepends=True)
        start_idx: int | None = None
        end_idx: int | None = None
        for i, ln in enumerate(lines):
            if start_marker in ln and start_idx is None:
                start_idx = i
            elif end_marker in ln and start_idx is not None and end_idx is None:
                end_idx = i
                break
        # Defensive: parser should always find both since we verified above.
        if start_idx is None or end_idx is None:
            return False

        # Absorb one preceding blank line (visual separator) so we don't
        # leave a stranded blank line between unrelated user content.
        removal_start = start_idx
        if removal_start > 0 and lines[removal_start - 1].strip() == "":
            removal_start -= 1

        new_text = "".join(lines[:removal_start] + lines[end_idx + 1 :])
        if new_text == text:
            return False
        _safe_replace(
            gitignore,
            new_text.encode("utf-8"),
            reason="gitignore-strip",
            project_dir=self.project_dir,
        )
        return True

    def _warn_orphan_user_level_managed_skills(self) -> bool:
        """WARN when `~/.claude/skills/.ai-hats-managed` exists.

        ai-hats has never written to ``~/.claude/skills/``.
        ``Surface.skills_export_dir`` for Claude used to point at the
        project-level ``<project>/.claude/skills`` mirror; permanent export
        was later removed entirely in favor of the per-session
        plugin-dir under ``<cache_root>/sessions/<sid>/plugin/``.
        Yet some user environments carry
        ``~/.claude/skills/.ai-hats-managed`` from a manual
        ``cp -r .claude/skills/ ~/.claude/skills/`` (the marker tagged
        along). That marker claims ai-hats ownership, but no refresh
        path exists — the dir drifts from source-of-truth forever and
        Claude Code's user-level skill auto-discovery serves stale
        content to sub-agents.

        Print one WARN per bump with a safe-remove instruction. We do
        NOT delete the directory ourselves: ai-hats never wrote it, so
        treating it as ours to discard would violate
        ``global_rule_destructive_actions §1``. Idempotent and
        non-self-healing — re-fires on every bump until the user
        removes the directory.

        Returns ``True`` when a WARN was emitted (test seam).
        """
        marker = claude_skills_dir(Path.home()) / AI_HATS_MANAGED_MARKER
        if not marker.exists():
            return False
        print(
            "[Warning] ⚠️  Orphan ai-hats marker detected: "
            "~/.claude/skills/.ai-hats-managed\n"
            "  ai-hats does not manage user-level Claude skills — they "
            "are session-scoped via per-session plugin-dir since v0.7.\n"
            "  The marker was likely created by a manual "
            "`cp -r .claude/skills/ ~/.claude/skills/`; the directory "
            "will drift from source-of-truth.\n"
            "  Safe to remove: `rm -rf ~/.claude/skills/`",
            file=sys.stderr,
        )
        return True

    def _warn_leaked_user_global_project_hooks(self, provider: Surface) -> bool:
        """WARN when the active surface leaked ai-hats project hooks into
        user-global config (double-fires + 404s off project-root). Detection is the
        provider's (Claude surface); this only reports. WARN only — never mutate.
        Returns ``True`` when a WARN was emitted (test seam)."""
        leaked = provider.leaked_user_global_project_hooks(Path.home())
        if not leaked:
            return False
        listing = "\n".join(f"    {cmd}" for cmd in leaked)
        print(
            "[Warning] ⚠️  Leaked ai-hats project hooks in user-global "
            "~/.claude/settings.json:\n"
            f"{listing}\n"
            "  ai-hats never writes user-global settings; these copies double-fire "
            "every hook and 404 off project-root.\n"
            "  These project hooks belong only in project `.claude/settings.json` "
            "— remove them from `~/.claude/settings.json`.",
            file=sys.stderr,
        )
        return True

    def _warn_leftover_hook_sidecars(self) -> bool:
        """WARN per skill still shipping a hook-bearing metadata.yaml.

        Proactive companion to the compose-guard
        (:class:`~ai_hats.models.LeftoverSidecarHooksError`): scans every
        resolved library layer (``self.library_paths``) and names each skill
        whose ``metadata.yaml`` still carries ``git_hooks`` / ``runtime_hooks``,
        with the migrate-by-hand remedy. Where the guard hard-fails the FIRST
        such skill it composes mid-session, this lists ALL of them at bump time
        — including library skills the active role does not compose, which the
        guard never reaches.

        Detection only — never rewrites or deletes (supervisor: the user
        migrates by hand). It lives here, in :meth:`_run_diagnostics`, not the
        one-shot migration registry, so it re-fires on every user-initiated
        bump until fixed and stays silent on per-session ``set_role``.

        Returns ``True`` when a WARN was emitted (test seam).
        """
        from .skill_sidecar import (
            leftover_sidecar_remedy,
            scan_leftover_hook_sidecars,
        )

        findings = scan_leftover_hook_sidecars(self.library_paths)
        for finding in findings:
            print(
                f"[ai-hats] WARN: {leftover_sidecar_remedy(finding.name, finding.keys)}",
                file=sys.stderr,
            )
        return bool(findings)

    def _check_venv_consistency(self) -> list[str]:
        """Thin seam delegating venv consistency check to :func:`health.check_venv_consistency`."""
        from .health import check_venv_consistency

        warnings = check_venv_consistency(self.project_dir)
        for w in warnings:
            print(w, file=sys.stderr)
        return warnings

    def relocate(self, new_dir: str) -> "RelocationResult":
        """Move the framework dir to ``new_dir`` (logic in relocation.py)."""
        from . import relocation

        return relocation.relocate(self, new_dir)


class HealthStatus(str, Enum):
    OK = "OK"
    MISSING = "Missing"
    #: The probe itself could not run — distinct from a resolved MISSING artefact.
    UNKNOWN = "Unknown"


class AssemblyError(RuntimeError):
    pass
