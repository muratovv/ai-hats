"""Tests for the live role catalog injected into the wizard prompt (HATS-625)."""

from __future__ import annotations

from pathlib import Path

import pytest

from ai_hats.models import ProjectConfig
from ai_hats.paths import PROJECT_CONFIG
from ai_hats.processing.catalog import _summary_from_prompt
from ai_hats.processing.roots import Root
from ai_hats.role_catalog import (
    ROLE_CATALOG_PLACEHOLDER,
    _layer_of,
    expand_role_catalog,
    render_role_catalog,
)


def _write_flat_role(libroot: Path, name: str, injection: str, priorities: list[str]) -> None:
    libroot.mkdir(parents=True, exist_ok=True)
    terms = [f"{name}::prompt"]
    (libroot / name).mkdir(parents=True, exist_ok=True)
    (libroot / name / "prompt.md").write_text(
        f"---\nschema_version: 1\ntype: prompt\nblock: body\n---\n{injection}\n"
    )
    if priorities:
        terms.append(f"{name}::priorities")
        body = "\n".join(f"{i + 1}. {p}" for i, p in enumerate(priorities))
        (libroot / name / "priorities.md").write_text(
            f"---\nschema_version: 1\ntype: prompt\nblock: PRIORITIES\n---\n{body}\n"
        )
    (libroot / f"{name}.yaml").write_text(
        f"schema_version: 1\ntype: composite\nexpr: {' + '.join(terms)}\ntags: [role, hitl]\n"
    )


@pytest.fixture
def fixture_roots(tmp_path):
    """Known flat role set across the four scopes (root name = layer)."""
    core, usage = tmp_path / "core", tmp_path / "usage"
    devlayer, userlib = tmp_path / "ai-hats-dev", tmp_path / "userlib"
    _write_flat_role(core, "wizard", "# ROLE: WIZARD\n\nbootstrap mentor.", ["User-clarity"])
    _write_flat_role(core, "judge", "# ROLE: JUDGE\n\njudge verdicts.", ["Decisiveness"])
    _write_flat_role(usage, "foo", "# ROLE: FOO DEVELOPER\n\nfoo prose.", ["Correctness", "Speed"])
    _write_flat_role(usage, "bar", "# ROLE: BAR\n\nbar prose.", ["Quality"])
    _write_flat_role(devlayer, "selfdev", "# ROLE: SELF DEV\n\ndevelops the engine.", ["Coherence"])
    _write_flat_role(userlib, "baz", "# ROLE: BAZ\n\nbaz prose.", ["Velocity"])
    return [Root(core), Root(usage), Root(devlayer), Root(userlib)]


@pytest.mark.parametrize(
    "injection,expected",
    [
        ("# ROLE: WEB / FRONTEND DEVELOPER\n\nYou build UIs.", "WEB / FRONTEND DEVELOPER"),
        ("# Some Heading\n\nbody", "Some Heading"),
        ("no heading here\nsecond line", "no heading here"),
        ("", ""),
        ("\n\n   \n", ""),
    ],
)
def test_summary_from_prompt(injection, expected):
    assert _summary_from_prompt(injection) == expected


@pytest.mark.parametrize(
    "path,expected",
    [
        (Path("/x/ai_hats/library/core/judge.yaml"), "core"),
        (Path("/x/ai_hats/library/usage/assistant.yaml"), "usage"),
        (Path("/x/ai_hats/library/usage/dev/go-dev.yaml"), "usage"),
        (Path("/x/ai_hats/library/ai-hats-dev/maintainer.yaml"), "ai-hats-dev"),
        (Path("/home/u/.ai-hats/library/myrole.yaml"), "user"),
        (Path("/proj/libraries/baz.yaml"), "user"),
    ],
)
def test_layer_of(path, expected):
    assert _layer_of(path) == expected


def _names(catalog: str) -> list[str]:
    import re

    return [m.group(1) for m in re.finditer(r"- \*\*(.+?)\*\*", catalog)]


def test_render_user_facing_exact_set(fixture_roots):
    catalog = render_role_catalog(fixture_roots, user_facing=True)
    assert _names(catalog) == ["bar", "baz", "foo"]


def test_render_carries_summary_and_priorities(fixture_roots):
    catalog = render_role_catalog(fixture_roots, user_facing=True)
    assert "- **foo** — FOO DEVELOPER · _Correctness, Speed_" in catalog


def test_render_all_includes_core(fixture_roots):
    catalog = render_role_catalog(fixture_roots, user_facing=False)
    assert _names(catalog) == ["bar", "baz", "foo", "judge", "selfdev", "wizard"]


def test_expand_noop_without_placeholder(tmp_path):
    text = "## Some prompt\nno placeholder here.\n"
    assert expand_role_catalog(text, tmp_path) == text


def _session_prompt(project: Path, role: str) -> str:
    from ai_hats.composition_seam import build_preview_payload
    from ai_hats.surfaces.claude.provider import ClaudeSurface
    from tests._plan_helpers import planned

    payload = build_preview_payload(project, role=role)
    assert payload.plan is not None and payload.layout is not None
    root = payload.layout.cache.session(f"sid-{role}")
    return planned(ClaudeSurface(), payload.plan, layout=payload.layout, root=root).prompt.text


def test_wizard_session_prompt_lists_live_roles(tmp_path):
    from ai_hats.assembler import Assembler

    project = tmp_path / "proj"
    project.mkdir()
    ProjectConfig(provider="claude", library_paths=[]).save(project / PROJECT_CONFIG)
    Assembler(project).init()

    content = _session_prompt(project, "initial-wizard")

    assert ROLE_CATALOG_PLACEHOLDER not in content
    assert "- **dev-web**" in content
    assert "- **assistant**" in content
    assert "- **dev-python**" in content
    assert "- **judge**" not in content
    assert "- **role-auditor**" not in content
    assert "- **initial-wizard**" not in content
    assert "- **maintainer**" not in content
    assert "- **role-curator**" not in content


def test_non_wizard_prompt_has_no_catalog(tmp_path):
    from ai_hats.assembler import Assembler

    project = tmp_path / "proj"
    project.mkdir()
    ProjectConfig(provider="claude", library_paths=[]).save(project / PROJECT_CONFIG)
    Assembler(project).init()

    content = _session_prompt(project, "assistant")

    assert ROLE_CATALOG_PLACEHOLDER not in content
    assert "- **dev-web**" not in content
