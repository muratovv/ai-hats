"""A copy of the old library or a customizations map refuses, and is not rewritten."""

from __future__ import annotations

from pathlib import Path

import pytest

from ai_hats.composition_seam import build_preview_payload
from ai_hats.paths import PROJECT_CONFIG
from ai_hats.processing.errors import ProcessingError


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
