"""Emission (ADR-0035 D9): the plan's composition half, and nothing else.

Texts are expanded for the project layout here, as the adapter expands them,
so the prompt and the skill documents are the bytes the agent reads.
"""

from __future__ import annotations

import hashlib

from ai_hats_core.layout import ProjectLayout

from ..diagnostics import Diagnostic, Level
from ..surfaces import Capability, CompositionPlan, LibraryArtifact, Skill
from .errors import ProcessingError
from .fold import Folded
from .hooks import project
from .names import Tree
from .parse import CapabilityEntity, Declared, Hook, PromptEntity, SkillEntity
from .prompt import assemble


def emit(
    folded: Folded,
    tree: Tree,
    *,
    identity: str,
    layout: ProjectLayout,
    diagnostics: list[Diagnostic],
) -> CompositionPlan:
    from ..placeholders import expand_fsm_edges_token, expand_path_placeholders
    from ..role_catalog import expand_role_catalog

    def member_text(text: str) -> str:
        return expand_role_catalog(expand_path_placeholders(text, layout), layout.root)

    def document(text: str) -> str:
        return expand_fsm_edges_token(expand_path_placeholders(text, layout), layout)

    skills: list[Skill] = []
    capabilities: list[Capability] = []
    seen_capabilities: dict[tuple[str, str], Capability] = {}
    library: list[LibraryArtifact] = []
    for name in folded.members:
        entity = tree.entities[name]
        if isinstance(entity, SkillEntity):
            skills.append(
                Skill(
                    name=name,
                    path=entity.path.resolve(),
                    content_digest=entity.content_digest,
                    document=document(entity.document),
                    on_path=entity.on_path,
                )
            )
            library.append(_artifact(entity, directory=True, content_digest=entity.content_digest))
        elif isinstance(entity, Hook):
            library.append(_file_artifact(entity))
        elif isinstance(entity, PromptEntity):
            library.append(_file_artifact(entity))
        elif isinstance(entity, CapabilityEntity):
            pair = (entity.surface, entity.key)
            first = seen_capabilities.get(pair)
            if first is not None:
                diagnostics.append(
                    Diagnostic(
                        Level.WARN,
                        f"{name}: duplicate capability ({entity.surface}, {entity.key}); "
                        f"already declared by {first.name}",
                        where=entity.path,
                    )
                )
            else:
                cap = Capability(name=name, surface=entity.surface, key=entity.key)
                seen_capabilities[pair] = cap
                capabilities.append(cap)
            library.append(_file_artifact(entity))
        elif isinstance(entity, Declared):
            raise ProcessingError(f"{name} is a {entity.type}: this term does not reach the plan")
    return CompositionPlan(
        identity=identity,
        prompt=assemble(folded, tree, diagnostics, expand=member_text),
        skills=tuple(skills),
        hooks=project(folded, tree, diagnostics),
        trace=folded.trace,
        dsl="re",
        library=tuple(library),
        capabilities=tuple(capabilities),
    )


def _artifact(
    entity: SkillEntity | Hook | PromptEntity | CapabilityEntity,
    *,
    directory: bool,
    content_digest: str,
):
    if not entity.relpath:
        raise ProcessingError(f"{entity.path}: no path from its layer root")
    return LibraryArtifact(
        source=entity.path.resolve(),
        relpath=entity.relpath,
        content_digest=content_digest,
        directory=directory,
    )


def _file_artifact(entity: Hook | PromptEntity | CapabilityEntity) -> LibraryArtifact:
    source = entity.path.resolve()
    return _artifact(
        entity,
        directory=False,
        content_digest=hashlib.sha256(source.read_bytes()).hexdigest(),
    )
