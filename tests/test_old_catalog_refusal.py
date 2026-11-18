"""A copy of the old library or a customizations map refuses, and is not rewritten."""

from __future__ import annotations

from pathlib import Path

import pytest

from ai_hats.composition_seam import build_preview_payload
from ai_hats.paths import PROJECT_CONFIG
from ai_hats.processing.errors import ProcessingError


def test_a_roles_only_catalog_does_not_launch_through_the_reference_reader(
    tmp_path: Path, monkeypatch
):
    """``roles/<name>/config.yaml`` with no flat composite is not a launch."""
    from ai_hats.composition_seam import build_composition_payload

    monkeypatch.setenv("AI_HATS_USER_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    project = tmp_path / "proj"
    lib = project / "libraries"
    role = lib / "roles" / "keeper"
    role.mkdir(parents=True)
    (role / "config.yaml").write_text(
        "name: keeper\npriorities: [Quality]\ninjection: OLD\n"
        "composition:\n  traits: []\n  rules: []\n  skills: []\n"
    )
    (project / PROJECT_CONFIG).write_text(
        "schema_version: 4\nai_hats_dir: .agent/ai-hats\nprovider: claude\ndefault_role: keeper\n"
    )

    with pytest.raises(ProcessingError, match="migrate_experimental.py") as caught:
        build_composition_payload(project, role_override="keeper", provider_name="claude")

    text = str(caught.value)
    assert str(role / "config.yaml") in text
    assert (role / "config.yaml").read_text().startswith("name: keeper")


def test_old_catalog_on_the_library_path_is_unchanged(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("AI_HATS_USER_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    project = tmp_path / "proj"
    project.mkdir()
    copy = tmp_path / "copy"
    (copy / "usage").mkdir(parents=True)
    role = copy / "core" / "roles" / "keeper" / "config.yaml"
    trait = copy / "core" / "traits" / "base" / "config.yaml"
    role.parent.mkdir(parents=True)
    trait.parent.mkdir(parents=True)
    role.write_text("name: keeper\ninjection: keep\n")
    trait.write_text("name: base\ninjection: t\n")
    before = {path: path.read_bytes() for path in (role, trait)}
    (project / PROJECT_CONFIG).write_text(
        "schema_version: 4\nai_hats_dir: .agent/ai-hats\nprovider: claude\n"
        f"library_paths:\n  - {copy}\n"
    )

    with pytest.raises(ProcessingError, match="migrate_experimental.py") as caught:
        build_preview_payload(project, role="keeper")

    text = str(caught.value)
    assert str(role) in text
    assert "--cutover" in text
    assert {path: path.read_bytes() for path in before} == before
