"""Unit tests for user-rules discovery and rendering (HATS-1203).

Two contracts: ``Assembler.user_rules`` finds the right files, and flat
composition renders them into every surface's prompt for schema-4 projects.
The e2e counterpart (``tests/e2e/test_user_rules_delivery.py``) proves they
reach a real session; these pin the edges cheaply.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from ai_hats_core import CompositionResult
from ai_hats_core.layout import ProjectLayout

from ai_hats.assembler import Assembler
from ai_hats.composition_seam import build_preview_payload
from ai_hats.models import ProjectConfig
from ai_hats.paths import PROJECT_CONFIG
from ai_hats.paths.constants import LIBRARY_LAYERS

REPO_ROOT = Path(__file__).resolve().parent.parent
LIBRARY_DIR = REPO_ROOT / "packages" / "ai-hats-library" / "src" / "ai_hats_library"
LIBRARY_LAYER_PATHS = [str(LIBRARY_DIR / layer) for layer in LIBRARY_LAYERS]

SECTION_USER_RULES = "## USER RULES"
SECTION_RULES = "## RULES"


def _write_rule(project: Path, stem: str, body: str = "body\n") -> Path:
    d = ProjectLayout.at(project).user_rules
    d.mkdir(parents=True, exist_ok=True)
    target = d / f"{stem}.md"
    target.write_text(body)
    return target


# --------------------------------------------------------------------- #
# Assembler.user_rules
# --------------------------------------------------------------------- #


def test_absent_directory_yields_empty(tmp_path: Path):
    """A project that never created ``user-rules/`` must not raise."""
    ProjectConfig(provider="claude", library_paths=[]).save(tmp_path / PROJECT_CONFIG)
    assert Assembler(tmp_path, library_paths=[]).user_rules() == ()


def test_empty_directory_yields_empty(tmp_path: Path):
    ProjectConfig(provider="claude", library_paths=[]).save(tmp_path / PROJECT_CONFIG)
    ProjectLayout.at(tmp_path).user_rules.mkdir(parents=True)
    assert Assembler(tmp_path, library_paths=[]).user_rules() == ()


def test_only_markdown_is_picked_up(tmp_path: Path):
    ProjectConfig(provider="claude", library_paths=[]).save(tmp_path / PROJECT_CONFIG)
    _write_rule(tmp_path, "keep")
    (ProjectLayout.at(tmp_path).user_rules / "notes.txt").write_text("ignored")
    (ProjectLayout.at(tmp_path).user_rules / "README.rst").write_text("ignored")
    assert [p.name for p in Assembler(tmp_path, library_paths=[]).user_rules()] == ["keep.md"]


def test_results_are_name_sorted(tmp_path: Path):
    """Sorted so the composed prompt is byte-stable across runs — the
    show-prompt/session equality contract depends on it."""
    ProjectConfig(provider="claude", library_paths=[]).save(tmp_path / PROJECT_CONFIG)
    for stem in ("zulu", "alpha", "mike"):
        _write_rule(tmp_path, stem)
    assert [p.stem for p in Assembler(tmp_path, library_paths=[]).user_rules()] == [
        "alpha",
        "mike",
        "zulu",
    ]


# --------------------------------------------------------------------- #
# CompositionResult.with_user_rules — frozen contract
# --------------------------------------------------------------------- #


def _bare_result() -> CompositionResult:
    return CompositionResult(name="r", priorities=[], rules=[], skills=[], injections=[])


def test_with_user_rules_defaults_to_empty():
    assert _bare_result().user_rules == ()


def test_with_user_rules_returns_copy_leaving_original_intact():
    """ADR-0005 §1 (composition value contract): derive, never mutate."""
    original = _bare_result()
    derived = original.with_user_rules([Path("a.md")])
    assert original.user_rules == ()
    assert derived.user_rules == (Path("a.md"),)
    assert derived is not original


def test_with_user_rules_normalizes_to_tuple():
    derived = _bare_result().with_user_rules(iter([Path("a.md")]))
    assert isinstance(derived.user_rules, tuple)


# --------------------------------------------------------------------- #
# Rendering — provider parity (V2)
# --------------------------------------------------------------------- #


@pytest.fixture
def maintainer_project(tmp_path: Path) -> Assembler:
    project = tmp_path / "proj"
    project.mkdir()
    ProjectConfig(
        provider="claude",
        library_paths=LIBRARY_LAYER_PATHS,
        ai_hats_dir=".agent/ai-hats",
        active_role="dev-python",
        default_role="dev-python",
    ).save(project / PROJECT_CONFIG)
    asm = Assembler(project, library_paths=[Path(p) for p in LIBRARY_LAYER_PATHS])
    asm.init()
    asm.set_role("dev-python", provider_name="claude")
    return asm


def _prompt(project_dir: Path, provider: str = "claude") -> str:
    payload = build_preview_payload(project_dir, role="dev-python", provider=provider)
    assert payload.plan is not None
    return payload.plan.prompt.text


ALL_PROVIDERS = ["claude", "agy", "cline"]


@pytest.mark.parametrize("provider_name", ALL_PROVIDERS)
def test_every_surface_renders_user_rules(maintainer_project, provider_name):
    """HATS-1203 R2: user rules live in the shared plan prompt, so claude,
    agy, and cline all carry the same rendered section."""
    _write_rule(maintainer_project.project_dir, "team", "Ledger id required.\n")

    prompt = _prompt(maintainer_project.project_dir, provider_name)

    assert SECTION_USER_RULES in prompt
    assert "### team" in prompt
    assert "Ledger id required." in prompt


def test_user_rules_render_after_framework_rules(maintainer_project):
    """R6 layout: project rules read as the more specific layer."""
    _write_rule(maintainer_project.project_dir, "team")

    prompt = _prompt(maintainer_project.project_dir)

    assert 0 <= prompt.find(SECTION_RULES) < prompt.find(SECTION_USER_RULES)


def test_multiple_rules_each_get_their_own_heading(maintainer_project):
    _write_rule(maintainer_project.project_dir, "alpha", "A body\n")
    _write_rule(maintainer_project.project_dir, "beta", "B body\n")

    prompt = _prompt(maintainer_project.project_dir)

    assert prompt.count(SECTION_USER_RULES) == 1
    assert prompt.find("### alpha") < prompt.find("### beta")


def test_no_section_without_rules(maintainer_project):
    """The overwhelmingly common case — no bare header, no stray separator."""
    assert SECTION_USER_RULES not in _prompt(maintainer_project.project_dir)


def test_blank_rule_file_does_not_emit_a_section(maintainer_project):
    """A whitespace-only file is indistinguishable from no rule at all."""
    _write_rule(maintainer_project.project_dir, "empty", "   \n\n")
    assert SECTION_USER_RULES not in _prompt(maintainer_project.project_dir)


def test_unreadable_rule_is_skipped_not_fatal(maintainer_project):
    """A rule the process cannot read must not take the whole session down —
    the prompt is built on every launch, so raising here bricks the CLI."""
    good = _write_rule(maintainer_project.project_dir, "good", "Good body\n")
    bad = _write_rule(maintainer_project.project_dir, "bad", "Bad body\n")
    bad.chmod(0o000)
    try:
        prompt = _prompt(maintainer_project.project_dir)
    finally:
        bad.chmod(0o644)

    assert "Good body" in prompt
    assert "Bad body" not in prompt
    assert good.exists()
