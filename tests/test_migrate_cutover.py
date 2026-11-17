"""In-place cutover of an old library root. The generator into experimental/ stays."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "migrate_experimental.py"

_TRAIT = (
    "name: alpha\ninjection: |\n  ALPHA\ncomposition:\n  traits: []\n  rules: []\n  skills: []\n"
)


def _run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, timeout=60
    )


def _old_root(tmp_path: Path) -> Path:
    root = tmp_path / "lib"
    for layer in ("core", "usage"):
        (root / layer).mkdir(parents=True)
    role = root / "core" / "traits" / "alpha"
    role.mkdir(parents=True)
    (role / "config.yaml").write_text(_TRAIT)
    (root / "core" / "KEEP.md").write_text("keep\n")
    return root


def _snapshot(root: Path) -> dict[str, bytes | str]:
    found: dict[str, bytes | str] = {}
    for path in sorted(root.rglob("*")):
        rel = str(path.relative_to(root))
        if path.is_symlink():
            found[rel] = f"-> {path.readlink()}"
        elif path.is_file():
            found[rel] = path.read_bytes()
    return found


def test_cutover_replaces_the_old_catalog_and_leaves_a_stray_file(tmp_path: Path) -> None:
    root = _old_root(tmp_path)
    first = _run("--root", str(root), "--cutover")
    assert first.returncode == 0, first.stderr
    assert not (root / "core" / "traits").exists()
    assert not (root / "experimental").exists()
    text = (root / "core" / "alpha.yaml").read_text()
    assert "type: composite" in text
    assert "ALPHA" in (root / "core" / "alpha" / "prompt.md").read_text()
    assert (root / "core" / "KEEP.md").read_text() == "keep\n"

    snapshot = _snapshot(root)
    second = _run("--root", str(root), "--cutover")
    assert second.returncode == 0, second.stderr
    assert _snapshot(root) == snapshot


def test_cutover_refuses_to_overwrite_a_file_outside_the_old_catalog(tmp_path: Path) -> None:
    root = _old_root(tmp_path)
    existing = root / "core" / "alpha.yaml"
    existing.write_text("hand-written\n")
    before = _snapshot(root)
    refused = _run("--root", str(root), "--cutover")
    assert refused.returncode == 1
    assert str(existing) in refused.stderr
    assert "move it aside" in refused.stderr
    assert _snapshot(root) == before
    assert (root / "core" / "traits" / "alpha" / "config.yaml").is_file()
