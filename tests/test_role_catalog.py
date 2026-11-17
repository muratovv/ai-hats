"""Tests for the live role catalog injected into the wizard prompt (HATS-625).

Two layers of guarantee:
- **Hermetic exact-set** (``fixture_resolver``): a tmp library with a known
  role set across core/usage/ai-hats-dev/user layers — asserts ``render_role_catalog``
  emits EXACTLY the intended user-facing roles, decoupled from the real
  catalog's growth.
- **Real-library property** (``test_wizard_session_prompt_*``): the actual
  ``initial-wizard`` composed + planned for the claude surface lists
  real user-facing roles (``dev-web``) and excludes engine-internal ones
  (``judge``) — catches real-catalog regressions.
"""

from __future__ import annotations


from pathlib import Path

import pytest
import yaml

from ai_hats.models import ProjectConfig
from ai_hats.resolver import LibraryResolver
from ai_hats.role_catalog import (
    ROLE_CATALOG_PLACEHOLDER,
    _layer_of,
    _summary_from_injection,
    expand_role_catalog,
    render_role_catalog,
)
from ai_hats.paths import PROJECT_CONFIG


# --------------------------------------------------------------------- #
# fixture library
# --------------------------------------------------------------------- #
def _write_role(libroot: Path, name: str, injection: str, priorities: list[str]) -> None:
    role_dir = libroot / "roles" / name
    role_dir.mkdir(parents=True)
    (role_dir / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "name": name,
                "priorities": priorities,
                "composition": {"traits": [], "rules": [], "skills": []},
                "injection": injection,
            },
            sort_keys=False,
        )
    )


@pytest.fixture
def fixture_resolver(tmp_path):
    """Known role set across the four scopes (libroot name = layer)."""
    core, usage = tmp_path / "core", tmp_path / "usage"
    devlayer, userlib = tmp_path / "ai-hats-dev", tmp_path / "userlib"
    _write_role(core, "wizard", "# ROLE: WIZARD\n\nbootstrap mentor.", ["User-clarity"])
    _write_role(core, "judge", "# ROLE: JUDGE\n\njudge verdicts.", ["Decisiveness"])
    _write_role(usage, "foo", "# ROLE: FOO DEVELOPER\n\nfoo prose.", ["Correctness", "Speed"])
    _write_role(usage, "bar", "# ROLE: BAR\n\nbar prose.", ["Quality"])
    _write_role(devlayer, "selfdev", "# ROLE: SELF DEV\n\ndevelops the engine.", ["Coherence"])
    _write_role(userlib, "baz", "# ROLE: BAZ\n\nbaz prose.", ["Velocity"])
    return LibraryResolver([core, usage, devlayer, userlib])


# --------------------------------------------------------------------- #
# _summary_from_injection
# --------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "injection,expected",
    [
        ("# ROLE: WEB / FRONTEND DEVELOPER\n\nYou build UIs.", "WEB / FRONTEND DEVELOPER"),
        ("# Some Heading\n\nbody", "Some Heading"),
        ("no heading here\nsecond line", "no heading here"),  # fallback: first non-empty
        ("", ""),
        ("\n\n   \n", ""),  # only blanks
    ],
)
def test_summary_from_injection(injection, expected):
    assert _summary_from_injection(injection) == expected


# --------------------------------------------------------------------- #
# _layer_of
# --------------------------------------------------------------------- #
@pytest.mark.parametrize(
    "path,expected",
    [
        (Path("/x/ai_hats/library/core/roles/judge"), "core"),
        (Path("/x/ai_hats/library/usage/roles/dev-web"), "usage"),
        (Path("/x/ai_hats/library/ai-hats-dev/roles/maintainer"), "ai-hats-dev"),
        (Path("/x/ai_hats/library/core/judge.yaml"), "core"),
        (Path("/x/ai_hats/library/usage/assistant.yaml"), "usage"),
        (Path("/x/ai_hats/library/usage/dev/go-dev.yaml"), "usage"),
        (Path("/x/ai_hats/library/ai-hats-dev/maintainer.yaml"), "ai-hats-dev"),
        (Path("/home/u/.ai-hats/roles/myrole"), "user"),
        (Path("/proj/libraries/roles/baz"), "user"),
    ],
)
def test_layer_of(path, expected):
    assert _layer_of(path) == expected


# --------------------------------------------------------------------- #
# render_role_catalog — hermetic exact set
# --------------------------------------------------------------------- #
def _names(catalog: str) -> list[str]:
    import re

    return [m.group(1) for m in re.finditer(r"- \*\*(.+?)\*\*", catalog)]


def test_render_user_facing_exact_set(fixture_resolver):
    catalog = render_role_catalog(fixture_resolver, user_facing=True)
    # EXACTLY the consumer-facing roles, sorted. Excluded: judge + wizard
    # (core, engine-internal) AND selfdev (ai-hats-dev, this repo's own
    # toolchain — a consuming project has no use for it).
    assert _names(catalog) == ["bar", "baz", "foo"]


def test_render_carries_summary_and_priorities(fixture_resolver):
    catalog = render_role_catalog(fixture_resolver, user_facing=True)
    assert "- **foo** — FOO DEVELOPER · _Correctness, Speed_" in catalog


def test_render_all_includes_core(fixture_resolver):
    catalog = render_role_catalog(fixture_resolver, user_facing=False)
    assert _names(catalog) == ["bar", "baz", "foo", "judge", "selfdev", "wizard"]


# --------------------------------------------------------------------- #
# expand_role_catalog — no-op fast path
# --------------------------------------------------------------------- #
def test_expand_noop_without_placeholder(tmp_path):
    # No placeholder → returned unchanged WITHOUT building an Assembler
    # (tmp_path has no ai-hats.yaml; building one would raise).
    text = "## Some prompt\nno placeholder here.\n"
    assert expand_role_catalog(text, tmp_path) == text


# --------------------------------------------------------------------- #
# real-library property test (through the plan)
# --------------------------------------------------------------------- #
# Editable installs map `ai_hats.library` to the INSTALL location, not this
# worktree. Point the project's library_paths at the worktree's library so
# composition AND expand_role_catalog see the in-progress wizard + roles
# (the role-curator recipe). builtin layers stay underneath; worktree wins
# last (override).
_WT_LIBRARY = (
    Path(__file__).resolve().parents[1] / "packages" / "ai-hats-library" / "src" / "ai_hats_library"
)
# All THREE builtin layers. The `ai-hats-dev` entry is load-bearing: without it
# this fixture cannot observe whether that layer reaches the catalog, and the
# leak it is meant to catch passes unseen.
_WT_LIBRARY_PATHS = [
    str(_WT_LIBRARY / "core"),
    str(_WT_LIBRARY / "usage"),
    str(_WT_LIBRARY / "ai-hats-dev"),
]


def _session_prompt(asm, role: str) -> str:
    """The prompt the surface hands the agent for ``role``, off the plan."""
    from ai_hats.surfaces.claude.provider import ClaudeSurface
    from tests._plan_helpers import composition_of, planned

    result = asm.composer.compose(role)
    composition = composition_of(result, layout=asm.layout, resolver=asm.resolver)
    root = asm.layout.cache.session(f"sid-{role}")
    return planned(ClaudeSurface(), composition, layout=asm.layout, root=root).prompt.text


def test_wizard_session_prompt_lists_live_roles(tmp_path):
    """The composed initial-wizard prompt carries the live catalog."""
    from ai_hats.assembler import Assembler

    project = tmp_path / "proj"
    project.mkdir()
    ProjectConfig(provider="claude", library_paths=_WT_LIBRARY_PATHS).save(project / PROJECT_CONFIG)
    asm = Assembler(project)
    asm.init()

    content = _session_prompt(asm, "initial-wizard")

    # placeholder fully expanded
    assert ROLE_CATALOG_PLACEHOLDER not in content
    # user-facing roles present (catalog line format)
    assert "- **dev-web**" in content
    assert "- **assistant**" in content
    assert "- **dev-python**" in content  # guarantee moved from test_role_split
    # engine-internal (core) roles excluded
    assert "- **judge**" not in content
    assert "- **role-auditor**" not in content
    assert "- **initial-wizard**" not in content
    # this repo's own toolchain (ai-hats-dev) excluded: a consuming project
    # cannot wear either, and the wizard recommends exactly one role from
    # the list it is given.
    assert "- **maintainer**" not in content
    assert "- **role-curator**" not in content


def test_non_wizard_prompt_has_no_catalog(tmp_path):
    """A role without the placeholder is unaffected (no catalog injected)."""
    from ai_hats.assembler import Assembler

    project = tmp_path / "proj"
    project.mkdir()
    ProjectConfig(provider="claude", library_paths=_WT_LIBRARY_PATHS).save(project / PROJECT_CONFIG)
    asm = Assembler(project)
    asm.init()

    content = _session_prompt(asm, "assistant")

    assert ROLE_CATALOG_PLACEHOLDER not in content
    assert "- **dev-web**" not in content  # no catalog block in a normal role
