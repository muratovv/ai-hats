"""The session's skill and standalone-hook mirrors as every surface derives them
from the composition half: tree entries, PATH directories, and hook manifest rows.
One derivation, so no surface mirrors or wires a component the others would not
(ADR-0036 D2)."""

from __future__ import annotations

import dataclasses
from pathlib import Path, PurePath

from ai_hats.env import ENV_LIBRARY_DIR
from ai_hats.fs_digest import dir_digest
from ai_hats.materialization import (
    MaterializationEntry,
    WriteKind,
    describe_mkdir,
    describe_write_text,
)
from ai_hats.paths.constants import HOOKS_LIB_DIRNAME

from .plan import CompositionPlan, Executable, MaterializationPlan, home_of, mirror_name

Rows = dict[str, list[dict[str, str]]]


def mirror_entries(composition: CompositionPlan, skills_root: Path) -> list[MaterializationEntry]:
    """Each skill's tree synced under ``skills_root``, its document written
    over the copy. No wipe — a session root is its own, and the sync leaves
    nothing stale behind."""
    entries: list[MaterializationEntry] = []
    for skill in composition.skills:
        dest = skills_root / mirror_name(skill)
        entries.append(
            MaterializationEntry(
                kind=WriteKind.COPY_TREE,
                target=dest,
                source=skill.path,
                tree_digest=skill.content_digest,
            )
        )
        if skill.document is not None:
            entries.append(describe_write_text(dest / "SKILL.md", skill.document))
    return entries


def library_entries(composition: CompositionPlan, catalog: Path) -> list[MaterializationEntry]:
    """Folded leaves under ``catalog``, each placed by the catalog clone."""
    entries = [describe_mkdir(catalog)]
    for artifact in composition.library:
        dest = catalog / artifact.relpath
        if artifact.directory:
            entries.append(
                MaterializationEntry(
                    kind=WriteKind.COPY_TREE,
                    target=dest,
                    source=artifact.source,
                    tree_digest=artifact.content_digest,
                    clone=True,
                )
            )
            continue
        entries.append(
            MaterializationEntry(
                kind=WriteKind.COPY_FILE,
                target=dest,
                source=artifact.source,
                clone=True,
            )
        )
    return entries


def publish_library(
    composition: CompositionPlan,
    root: Path,
    entries: list[MaterializationEntry],
    env: dict[str, str],
) -> None:
    """Catalog entries and ``AI_HATS_LIBRARY_DIR``. A reference plan calls none of this."""
    if composition.dsl != "re":
        return
    catalog = root / "library"
    entries.extend(library_entries(composition, catalog))
    env[ENV_LIBRARY_DIR] = str(catalog)


def published(plan: MaterializationPlan) -> MaterializationPlan:
    """The plan plus the catalog. A reference plan is returned as it arrived."""
    if plan.composition.dsl != "re":
        return plan
    entries = list(plan.entries)
    env = dict(plan.env)
    publish_library(plan.composition, plan.root, entries, env)
    return dataclasses.replace(plan, entries=tuple(entries), env=env)


def path_dirs(composition: CompositionPlan, skills_root: Path) -> list[Path]:
    """The mirrored directories the agent calls scripts from, in composition order."""
    return [skills_root / mirror_name(s) / d for s in composition.skills for d in s.on_path]


def _standalone_home(run: Executable, composition: CompositionPlan) -> tuple[Path, PurePath] | None:
    if home_of(run, composition.skills) is not None:
        return None
    root = run.declaration_dir
    if root is None or not run.path.is_relative_to(root):
        raise ValueError(
            f"hook runs {run.path}, outside every composed skill and its declaring hook bundle"
        )
    return root, PurePath(run.path.relative_to(root))


def hook_entries(
    composition: CompositionPlan, hooks_root: Path, *, hook_lib: Path | None = None
) -> list[MaterializationEntry]:
    """Standalone hook bundles plus the shared ``_lib`` helper tree."""
    entries: list[MaterializationEntry] = []
    seen: dict[Path, Path] = {}
    executables = [(hook.run, True) for hook in composition.hooks.runtime]
    executables.extend(
        (hook.run, False) for hook in composition.hooks.external if hook.run is not None
    )
    for run, required in executables:
        if home_of(run, composition.skills) is not None:
            continue
        source = run.declaration_dir
        if source is None or not run.path.is_relative_to(source):
            if required:
                _standalone_home(run, composition)
            continue
        if source.name == HOOKS_LIB_DIRNAME:
            raise ValueError(
                f"hook bundle {source} uses reserved mirror name {HOOKS_LIB_DIRNAME!r}"
            )
        target = hooks_root / source.name
        previous = seen.get(target)
        if previous == source:
            continue
        if previous is not None:
            raise ValueError(f"hook bundles {previous} and {source} both mirror to {target}")
        seen[target] = source
        entries.append(
            MaterializationEntry(
                kind=WriteKind.COPY_TREE,
                target=target,
                source=source,
                tree_digest=run.declaration_digest,
            )
        )
    if hook_lib is not None and hook_lib.is_dir() and executables:
        entries.append(
            MaterializationEntry(
                kind=WriteKind.COPY_TREE,
                target=hooks_root / HOOKS_LIB_DIRNAME,
                source=hook_lib,
                tree_digest=dir_digest(hook_lib),
            )
        )
    return entries


def manifest_rows(
    composition: CompositionPlan, skills_root: Path, hooks_root: Path | None = None
) -> Rows:
    """``{event: [row, ...]}`` — commands point into the session's skill or hook mirror."""
    rows: Rows = {}
    for hook in composition.hooks.runtime:
        home = home_of(hook.run, composition.skills)
        if home is not None:
            skill, inside = home
            name = mirror_name(skill)
            command = skills_root / name / inside
        else:
            if hooks_root is None:
                raise ValueError("a standalone runtime hook requires its hook mirror root")
            source, inside = _standalone_home(hook.run, composition)
            name = source.name
            command = hooks_root / name / inside
        rows.setdefault(hook.at.value, []).append(
            {
                "matcher": hook.matcher,
                "command": str(command),
                "tag": f"ai-hats:{name}:{hook.at.value}:{hook.matcher}:{inside.stem}",
            }
        )
    return rows


__all__ = [
    "Rows",
    "hook_entries",
    "library_entries",
    "manifest_rows",
    "mirror_entries",
    "path_dirs",
    "publish_library",
    "published",
]
