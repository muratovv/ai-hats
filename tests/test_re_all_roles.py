"""Every shipped role's candidate plan matches the reference, overlays off."""

from __future__ import annotations

from pathlib import Path

import ai_hats_library
import pytest
import yaml

from ai_hats.composition_seam import build_plan_preview, build_preview_payload
from ai_hats.models import ProjectConfig
from ai_hats.paths import PROJECT_CONFIG

_LAYERS = ("core", "usage", "ai-hats-dev")


def _shipped_roles() -> list[str]:
    lib = Path(ai_hats_library.__file__).resolve().parent
    names: list[str] = []
    for layer in _LAYERS:
        base = lib / layer
        for config in sorted(base.rglob("*.yaml")):
            data = yaml.safe_load(config.read_text()) or {}
            if data.get("type") != "composite" or "role" not in (data.get("tags") or []):
                continue
            names.append("::".join(config.relative_to(base).with_suffix("").parts))
    assert names, "the flat shipped-role catalog must not be empty"
    return names


def _skills(plan) -> set[str]:
    return {skill.name for skill in plan.skills}


def _members(plan) -> set[str]:
    return {member.name for block in plan.prompt.blocks for member in block.members}


def _member_texts(plan) -> dict[str, str]:
    return {member.name: member.text for block in plan.prompt.blocks for member in block.members}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AI_HATS_USER_HOME", str(tmp_path / "home"))
    root = tmp_path / "proj"
    root.mkdir()
    ProjectConfig(provider="claude", library_paths=[]).save(root / PROJECT_CONFIG)
    return root


@pytest.mark.parametrize("role", _shipped_roles())
def test_the_candidate_matches_the_shipped_role(project: Path, role: str) -> None:
    reference = build_plan_preview(project, role=role).plan
    candidate = build_preview_payload(project, role=role, experimental=True).plan
    assert candidate is not None and reference is not None
    assert _skills(candidate) == _skills(reference)
    assert _members(candidate) == _members(reference)
    assert _member_texts(candidate) == _member_texts(reference)


def test_an_extra_skill_name_is_not_the_shipped_set(project: Path) -> None:
    skills = _skills(build_plan_preview(project, role="maintainer").plan)
    assert "skills::hatrack" in skills
    assert skills | {"skills::not-a-real-skill"} != skills
