"""Flat-library discovery — listing roles, traits, rules, skills, and initial injections."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .parse import CapabilityEntity, Composite, Entity, PromptEntity, SkillEntity
from .roots import Root, read_roots


@dataclass(frozen=True)
class CapabilityEntry:
    """Summary of one flat ``type: capability`` entity."""

    name: str
    surface: str
    key: str
    summary: str


@dataclass(frozen=True)
class RoleEntry:
    """Summary of one flat composite tagged ``role``."""

    name: str
    path: Path
    summary: str
    priorities: tuple[str, ...]
    traits_count: int
    rules_count: int
    skills_count: int


def merged_entities(roots: Sequence[Root]) -> dict[str, Entity]:
    """Last-wins map of full entity name → entity across flat ``roots``."""
    library = read_roots(roots, [])
    found: dict[str, Entity] = {}
    for layer in library.layers:
        for entity in layer.entities:
            found[entity.name] = entity
    return found


def list_roles(roots: Sequence[Root]) -> list[str]:
    """Sorted full names of composites tagged ``role``."""
    entities = merged_entities(roots)
    return sorted(
        name
        for name, entity in entities.items()
        if isinstance(entity, Composite) and "role" in entity.tags
    )


def list_traits(roots: Sequence[Root]) -> list[str]:
    """Sorted full names of composites not tagged ``role``."""
    entities = merged_entities(roots)
    return sorted(
        name
        for name, entity in entities.items()
        if isinstance(entity, Composite) and "role" not in entity.tags
    )


def list_rules(roots: Sequence[Root]) -> list[str]:
    """Sorted rule names (``rules::`` prefix stripped)."""
    entities = merged_entities(roots)
    return sorted(
        name.removeprefix("rules::")
        for name, entity in entities.items()
        if isinstance(entity, PromptEntity) and name.startswith("rules::")
    )


def list_skills(roots: Sequence[Root]) -> list[str]:
    """Sorted skill names (``skills::`` prefix stripped)."""
    entities = merged_entities(roots)
    return sorted(
        name.removeprefix("skills::")
        for name, entity in entities.items()
        if isinstance(entity, SkillEntity) and name.startswith("skills::")
    )


def list_capabilities(roots: Sequence[Root]) -> list[CapabilityEntry]:
    """Sorted summaries of every ``type: capability`` entity across ``roots``."""
    entities = merged_entities(roots)
    return [
        CapabilityEntry(
            name=name,
            surface=entity.surface,
            key=entity.key,
            summary=entity.summary or "",
        )
        for name in sorted(entities)
        if isinstance((entity := entities[name]), CapabilityEntity)
    ]


def _resolve_term(term: str, entities: dict[str, Entity]) -> Entity | None:
    if term in entities:
        return entities[term]
    suffix = f"::{term}"
    matches = [entity for name, entity in entities.items() if name.endswith(suffix)]
    return matches[0] if len(matches) == 1 else None


def _summary_from_prompt(text: str) -> str:
    lines = text.splitlines()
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


def _priorities_from_prompt(text: str) -> tuple[str, ...]:
    items: list[str] = []
    for line in text.splitlines():
        cleaned = re.sub(r"^\s*\d+\.\s*", "", line).strip()
        if cleaned and not cleaned.startswith("#"):
            items.append(cleaned)
    return tuple(items)


def list_role_entries(roots: Sequence[Root]) -> list[RoleEntry]:
    """Sorted summaries of every composite tagged ``role`` across ``roots``."""
    entities = merged_entities(roots)
    entries: list[RoleEntry] = []
    for name in sorted(entities):
        entity = entities[name]
        if not isinstance(entity, Composite) or "role" not in entity.tags:
            continue
        prompt_entity = entities.get(f"{name}::prompt")
        prompt_text = prompt_entity.text if isinstance(prompt_entity, PromptEntity) else ""
        summary = entity.summary or _summary_from_prompt(prompt_text)

        prio_entity = entities.get(f"{name}::priorities")
        prio_text = prio_entity.text if isinstance(prio_entity, PromptEntity) else ""
        priorities = _priorities_from_prompt(prio_text)

        traits_count = 0
        rules_count = 0
        skills_count = 0
        for term in entity.expr.terms:
            if term.sign <= 0:
                continue
            target = _resolve_term(term.name, entities)
            if isinstance(target, Composite):
                traits_count += 1
            elif isinstance(target, PromptEntity) and target.name.startswith("rules::"):
                rules_count += 1
            elif isinstance(target, SkillEntity):
                skills_count += 1

        entries.append(
            RoleEntry(
                name=name,
                path=entity.path,
                summary=summary,
                priorities=priorities,
                traits_count=traits_count,
                rules_count=rules_count,
                skills_count=skills_count,
            )
        )
    return entries


def resolve_initial_injection(library_paths: Sequence[Path], name: str) -> Path | None:
    """Last-wins search for ``initial_injections/<name>.md`` across ``library_paths``."""
    result: Path | None = None
    for lib_path in library_paths:
        candidate = lib_path / "initial_injections" / f"{name}.md"
        if candidate.is_file():
            result = candidate
    return result


def read_rule_body(path: Path) -> str:
    """Read a flat ``rules/<name>.md`` (stripping YAML frontmatter) or legacy ``rule.md``."""
    if path.is_file():
        text = path.read_text()
        if text.startswith("---\n"):
            parts = text.split("---", 2)
            if len(parts) == 3:
                return parts[2].lstrip("\n")
        return text
    rule_md = path / "rule.md"
    return rule_md.read_text() if rule_md.exists() else ""
