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


def test_cutover_refuses_a_changed_experimental_shadow(tmp_path: Path) -> None:
    """A hand edit in the active shadow must survive a refused cutover byte-for-byte."""
    root = _old_root(tmp_path)
    shadow = root / "experimental" / "core" / "alpha.yaml"
    shadow.parent.mkdir(parents=True)
    shadow.write_text("USER EDIT\n")
    before = _snapshot(root)

    result = _run("--root", str(root), "--cutover")

    assert result.returncode == 1
    assert str(shadow) in result.stderr
    assert "move it aside" in result.stderr
    assert _snapshot(root) == before


def test_cutover_removes_a_byte_identical_generated_shadow(tmp_path: Path) -> None:
    root = _old_root(tmp_path)
    generated = _run("--root", str(root))
    assert generated.returncode == 0, generated.stderr
    assert (root / "experimental" / "core" / "alpha.yaml").is_file()

    result = _run("--root", str(root), "--cutover")

    assert result.returncode == 0, result.stderr
    assert not (root / "experimental").exists()
    assert (root / "core" / "alpha.yaml").is_file()


def test_cutover_refuses_a_shadow_file_the_migration_does_not_carry(tmp_path: Path) -> None:
    """An edit that exists only under experimental/ is not deleted in silence."""
    root = _old_root(tmp_path)
    note = root / "experimental" / "core" / "HAND.md"
    note.parent.mkdir(parents=True)
    note.write_text("do not lose\n")
    before = _snapshot(root)

    refused = _run("--root", str(root), "--cutover")
    assert refused.returncode == 1
    assert str(note) in refused.stderr
    assert _snapshot(root) == before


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


def _standalone_root(tmp_path: Path) -> Path:
    root = tmp_path / "standalone"
    (root / "roles" / "custom-role").mkdir(parents=True)
    (root / "roles" / "custom-role" / "config.yaml").write_text(
        "name: custom-role\n"
        "priorities:\n  - Clarity\n"
        "injection: |\n  # CUSTOM ROLE\n"
        "composition:\n"
        "  traits: [trait-base, my-trait]\n"
        "  skills: [my-skill]\n"
    )
    (root / "traits" / "my-trait").mkdir(parents=True)
    (root / "traits" / "my-trait" / "config.yaml").write_text(
        "name: my-trait\n"
        "injection: |\n  MY TRAIT\n"
        "composition:\n"
        "  rules: [my-rule, rule_backlog_discipline]\n"
    )
    (root / "rules" / "my-rule").mkdir(parents=True)
    (root / "rules" / "my-rule" / "rule.md").write_text("Always verify.\n")
    (root / "skills" / "my-skill").mkdir(parents=True)
    (root / "skills" / "my-skill" / "SKILL.md").write_text(
        "---\nname: my-skill\ndescription: d\nai_hats:\n  git_hooks:\n"
        "    pre-commit: [check.sh]\n---\n# My Skill\n"
    )
    (root / "skills" / "my-skill" / "check.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
    (root / "skills" / "orphan-skill").mkdir(parents=True)
    (root / "skills" / "orphan-skill" / "SKILL.md").write_text(
        "---\nname: orphan-skill\ndescription: d\n---\n# Orphan\n"
    )
    (root / "KEEP.md").write_text("keep\n")
    return root


def test_cutover_migrates_a_standalone_library_root_and_is_idempotent(tmp_path: Path) -> None:
    root = _standalone_root(tmp_path)

    first = _run("--root", str(root), "--cutover")
    assert first.returncode == 0, first.stderr
    assert not (root / "roles").exists()
    assert not (root / "traits").exists()
    assert not (root / "rules" / "my-rule").exists()
    assert not (root / "core").exists()
    assert not (root / "experimental").exists()

    role_yaml = (root / "custom-role.yaml").read_text()
    assert "tags: [role, hitl]" in role_yaml
    assert "trait-base" in role_yaml and "my-trait" in role_yaml and "my-skill" in role_yaml
    assert "check" in role_yaml
    assert "MY TRAIT" in (root / "my-trait" / "prompt.md").read_text()
    trait_yaml = (root / "my-trait.yaml").read_text()
    assert "my-rule" in trait_yaml
    assert "rules::rule_backlog_discipline" in trait_yaml
    assert "Always verify." in (root / "rules" / "my-rule.md").read_text()
    assert "type: skill" in (root / "skills" / "my-skill" / "SKILL.md").read_text()
    assert "git_hooks" not in (root / "skills" / "my-skill" / "SKILL.md").read_text()
    assert "kind: git" in (root / "hooks" / "my-skill" / "check.yaml").read_text()
    assert "type: skill" in (root / "skills" / "orphan-skill" / "SKILL.md").read_text()
    assert (root / "KEEP.md").read_text() == "keep\n"

    snapshot = _snapshot(root)
    second = _run("--root", str(root), "--cutover")
    assert second.returncode == 0, second.stderr
    assert _snapshot(root) == snapshot


def test_cutover_standalone_refuses_clashing_file_without_touching_disk(tmp_path: Path) -> None:
    root = _standalone_root(tmp_path)
    clash = root / "my-trait.yaml"
    clash.write_text("hand-written\n")
    before = _snapshot(root)

    refused = _run("--root", str(root), "--cutover")
    assert refused.returncode == 1
    assert str(clash) in refused.stderr
    assert "move it aside" in refused.stderr
    assert _snapshot(root) == before


def test_cutover_preserves_executable_bits_on_skill_scripts(tmp_path: Path) -> None:
    """P2 #7: _place must copy file mode bits so hook scripts stay executable."""
    root = _standalone_root(tmp_path)
    script = root / "skills" / "my-skill" / "check.sh"
    script.chmod(0o755)

    res = _run("--root", str(root), "--cutover")
    assert res.returncode == 0, res.stderr
    assert script.stat().st_mode & 0o111


def test_cutover_refuses_unexpected_files_inside_old_catalogs(tmp_path: Path) -> None:
    """P2 #7: extra user files inside roles/, traits/, or rules/<name>/ must not be silently rmtree'd."""
    root = _standalone_root(tmp_path)
    extra = root / "traits" / "my-trait" / "notes.md"
    extra.write_text("precious human notes\n")
    before = _snapshot(root)

    refused = _run("--root", str(root), "--cutover")
    assert refused.returncode == 1
    assert str(extra) in refused.stderr
    assert "unexpected file" in refused.stderr
    assert _snapshot(root) == before


def test_cutover_preserves_worktree_on_events_across_yaml_1_1(tmp_path: Path) -> None:
    """YAML 1.1 parses unquoted ``on:`` as True; emitted hook must quote ``"on"`` for parse_yaml."""
    from ai_hats.processing.parse import parse_yaml

    root = tmp_path / "lib"
    skill = root / "skills" / "drain"
    (skill / "hooks").mkdir(parents=True)
    (skill / "hooks" / "drain.sh").write_text("#!/usr/bin/env bash\nexit 0\n")
    (skill / "SKILL.md").write_text(
        "---\nname: drain\ndescription: d\nai_hats:\n  worktree:\n    wt_out:\n"
        "      - script: hooks/drain.sh\n        on: [merge, discard, cleanup]\n---\n# Drain\n"
    )

    res = _run("--root", str(root), "--cutover")
    assert res.returncode == 0, res.stderr
    hook_path = root / "hooks" / "drain" / "drain.yaml"
    assert '"on": [merge, discard, cleanup]' in hook_path.read_text()
    parsed = parse_yaml(hook_path, "hooks::drain::drain")
    assert parsed is not None
    assert parsed.on == ("merge", "discard", "cleanup")


def test_cutover_disambiguates_multi_binding_runtime_hooks(tmp_path: Path) -> None:
    """One script bound to multiple (event, matcher) rows emits distinct hook files and composite terms."""
    from ai_hats.processing.parse import parse_yaml

    root = tmp_path / "lib"
    (root / "traits" / "guard").mkdir(parents=True)
    (root / "traits" / "guard" / "config.yaml").write_text(
        "name: guard\ninjection: GUARD\ncomposition:\n  skills: [board-guard]\n"
    )
    skill = root / "skills" / "board-guard"
    (skill / "hooks").mkdir(parents=True)
    (skill / "hooks" / "board_guard.py").write_text("print('ok')\n")
    (skill / "SKILL.md").write_text(
        "---\nname: board-guard\ndescription: d\nai_hats:\n  runtime_hooks:\n"
        "    PreToolUse:\n"
        "      - matcher: Edit|Write\n        script: hooks/board_guard.py\n"
        "      - matcher: Bash\n        script: hooks/board_guard.py\n"
        "    PostToolUse:\n"
        "      - matcher: Bash\n        script: hooks/board_guard.py\n"
        "---\n# Guard\n"
    )

    res = _run("--root", str(root), "--cutover")
    assert res.returncode == 0, res.stderr
    hook_files = sorted((root / "hooks" / "board-guard").glob("*.yaml"))
    assert len(hook_files) == 3
    parsed_pairs = set()
    for hf in hook_files:
        entity = parse_yaml(hf, f"hooks::board-guard::{hf.stem}")
        assert entity is not None
        parsed_pairs.add((entity.at, entity.matcher))
    assert parsed_pairs == {
        ("PreToolUse", "Edit|Write"),
        ("PreToolUse", "Bash"),
        ("PostToolUse", "Bash"),
    }
    trait_yaml = (root / "guard.yaml").read_text()
    for hf in hook_files:
        assert hf.stem in trait_yaml


def test_cutover_ignores_empty_legacy_hooks_and_mcp_but_refuses_non_empty(tmp_path: Path) -> None:
    """Empty legacy composition.hooks/mcp keys from schema v2 cut over cleanly; non-empty still refuses."""
    ok_root = tmp_path / "ok"
    (ok_root / "roles" / "critic").mkdir(parents=True)
    (ok_root / "roles" / "critic" / "config.yaml").write_text(
        "name: critic\ninjection: CRITIC\ncomposition:\n  traits: [trait-base]\n"
        "  hooks:\n    session_start: []\n    session_end: []\n  mcp: []\n"
    )
    res = _run("--root", str(ok_root), "--cutover")
    assert res.returncode == 0, res.stderr
    assert (ok_root / "critic.yaml").is_file()

    bad_root = tmp_path / "bad"
    (bad_root / "roles" / "critic").mkdir(parents=True)
    (bad_root / "roles" / "critic" / "config.yaml").write_text(
        "name: critic\ninjection: CRITIC\ncomposition:\n  traits: [trait-base]\n  mcp: [postgres]\n"
    )
    refused = _run("--root", str(bad_root), "--cutover")
    assert refused.returncode == 1
    assert "unknown composition key" in refused.stderr
