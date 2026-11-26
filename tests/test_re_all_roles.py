"""Every shipped role composes cleanly through the flat library."""

from __future__ import annotations

from pathlib import Path

import ai_hats_library
import pytest
import yaml

from ai_hats.composition_seam import build_preview_payload
from ai_hats.diagnostics import Level
from ai_hats.models import ProjectConfig
from ai_hats.paths import PROJECT_CONFIG

_REPO_ROOT = Path(__file__).resolve().parent.parent
_LAYERS = ("core", "usage")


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


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AI_HATS_USER_HOME", str(tmp_path / "home"))
    root = tmp_path / "proj"
    root.mkdir()
    ProjectConfig(provider="claude", library_paths=[]).save(root / PROJECT_CONFIG)
    return root


@pytest.mark.parametrize("role", _shipped_roles())
def test_every_shipped_role_composes_cleanly(project: Path, role: str) -> None:
    payload = build_preview_payload(project, role=role)
    assert payload.plan is not None
    assert payload.plan.identity == role
    assert payload.plan.prompt.text.strip()
    fatal = [d.text for d in payload.diagnostics if d.level is Level.FATAL]
    assert fatal == [], fatal


def test_trait_agent_carries_hatrack(project: Path) -> None:
    payload = build_preview_payload(project, role="trait-agent")
    assert payload.plan is not None
    skills = {skill.name for skill in payload.plan.skills}
    assert "skills::hatrack" in skills
    assert skills | {"skills::not-a-real-skill"} != skills


def test_repo_local_customization_composes_maintainer_and_behaviorist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AI_HATS_USER_HOME", str(tmp_path / "home"))
    root = tmp_path / "proj"
    root.mkdir()
    ProjectConfig(provider="claude", library_paths=[str(_REPO_ROOT / "libraries")]).save(
        root / PROJECT_CONFIG
    )
    for role in ("maintainer", "behaviorist"):
        payload = build_preview_payload(root, role=role)
        assert payload.plan is not None
        assert payload.plan.identity == role
        assert "AI-HATS REPOSITORY DISCIPLINE" in payload.plan.prompt.text
        fatal = [d.text for d in payload.diagnostics if d.level is Level.FATAL]
        assert fatal == [], fatal
