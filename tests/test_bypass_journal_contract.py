"""HATS-1407 — the two bypass-journal writers must not drift apart.

The shell twin serves git hooks, the Python twin serves the stdlib-only
PreToolUse hooks. They are separate implementations of one line format, so a
field added to one and forgotten in the other would split the journal into two
incompatible halves that a reader silently mis-parses.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
HOOKS = REPO_ROOT / "packages/ai-hats-library/src/ai_hats_library/hooks"
SH = HOOKS / "bypass_journal.sh"
PY = HOOKS / "bypass_journal.py"


def _python_fields() -> tuple[str, ...]:
    spec = importlib.util.spec_from_file_location("bypass_journal", PY)
    module = importlib.util.module_from_spec(spec)
    sys.modules["bypass_journal"] = module
    spec.loader.exec_module(module)
    return module.FIELDS


LIBRARY = HOOKS.parent


def _layer_hook_scripts() -> list[Path]:
    """Every hook script under `core/` and `usage/` (skill-homed and standalone)."""
    return sorted(
        p
        for layer in ("core", "usage")
        for glob in ("skills/*/hooks/*", "hooks/*/hooks/*")
        for p in (LIBRARY / layer).glob(glob)
        if p.is_file() and p.suffix in (".py", ".sh") and not p.name.startswith("bypass_journal")
    )


def test_no_layer_carries_duplicate_bypass_journal_files_or_symlinks():
    """Shared hook helpers live once in ``ai_hats_library/hooks/`` and reach hooks
    via ``AI_HATS_HOOK_LIB`` / ``AI_HATS_BYPASS_JOURNAL`` — never sibling symlinks."""
    strays = [
        str(p.relative_to(REPO_ROOT))
        for layer in ("core", "usage")
        for p in (LIBRARY / layer).rglob("bypass_journal.*")
    ]
    assert not strays, f"duplicate/symlinked bypass_journal files found: {strays}"


def test_every_journalling_hook_resolves_shared_hook_lib():
    """Every hook script that journals reads ``AI_HATS_HOOK_LIB`` (Python) or
    ``AI_HATS_BYPASS_JOURNAL`` (Bash) rather than assuming a sibling copy."""
    scripts = _layer_hook_scripts()
    assert scripts, "positive control: layer hook scripts must be discovered"
    bad: list[str] = []
    for script in scripts:
        body = script.read_text(errors="replace")
        if script.suffix == ".py" and "from bypass_journal import" in body:
            if "AI_HATS_HOOK_LIB" not in body:
                bad.append(str(script.relative_to(REPO_ROOT)))
        elif script.suffix == ".sh" and "bypass_journal.sh" in body:
            if "AI_HATS_BYPASS_JOURNAL" not in body:
                bad.append(str(script.relative_to(REPO_ROOT)))
    assert not bad, f"journalling hooks missing AI_HATS_HOOK_LIB/AI_HATS_BYPASS_JOURNAL: {bad}"


@pytest.mark.integration
def test_both_writers_produce_the_same_keys_on_a_real_repo(tmp_path: Path):
    """End-to-end: one repo, one line from each writer, identical key sets."""
    subprocess.run(["git", "init", "--quiet"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.email", "t@e.x"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=str(tmp_path), check=True)

    subprocess.run(
        ["bash", "-c", f'. "{SH}" && ai_hats_journal_bypass hatch SHELL_VAR'],
        cwd=str(tmp_path),
        check=True,
        capture_output=True,
    )
    subprocess.run(
        [
            sys.executable,
            "-c",
            f"import sys; sys.path.insert(0, {str(HOOKS)!r});"
            " from bypass_journal import journal_bypass;"
            " journal_bypass('hatch', 'PY_VAR')",
        ],
        cwd=str(tmp_path),
        check=True,
        capture_output=True,
    )

    lines = (tmp_path / ".git/ai-hats/bypasses.jsonl").read_text().splitlines()
    assert len(lines) == 2, lines
    shell_entry, py_entry = (json.loads(line) for line in lines)

    py_fields = _python_fields()
    assert tuple(shell_entry.keys()) == py_fields
    assert tuple(py_entry.keys()) == py_fields
    assert shell_entry["reason"] == "SHELL_VAR"
    assert py_entry["reason"] == "PY_VAR"


@pytest.mark.integration
def test_both_writers_handle_multiline_and_escaping_identically(tmp_path: Path):
    """Assert both shell and python writers emit strictly valid single-line JSONL for multiline commands and quotes."""
    import os

    subprocess.run(["git", "init", "--quiet"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.email", "t@e.x"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=str(tmp_path), check=True)

    multiline_cmd = 'echo "hello"\necho "world"\ttab'

    env = dict(os.environ)
    env["CMD_VAL"] = multiline_cmd
    subprocess.run(
        [
            "bash",
            "-c",
            f'. "{SH}" && ai_hats_journal_bypass hatch SHELL_VAR "$CMD_VAL" "session-1"',
        ],
        cwd=str(tmp_path),
        check=True,
        capture_output=True,
        env=env,
    )

    subprocess.run(
        [
            sys.executable,
            "-c",
            f"import sys; sys.path.insert(0, {str(HOOKS)!r});"
            " from bypass_journal import journal_bypass;"
            " journal_bypass('hatch', 'PY_VAR', cmd=sys.argv[1], session_id='session-1')",
            multiline_cmd,
        ],
        cwd=str(tmp_path),
        check=True,
        capture_output=True,
    )

    raw_content = (tmp_path / ".git/ai-hats/bypasses.jsonl").read_text()
    lines = raw_content.splitlines()
    assert len(lines) == 2, f"Expected 2 lines in JSONL, got {len(lines)}. Raw:\n{raw_content}"

    shell_entry = json.loads(lines[0])
    py_entry = json.loads(lines[1])

    assert shell_entry["cmd"] == multiline_cmd
    assert py_entry["cmd"] == multiline_cmd


@pytest.mark.integration
def test_shell_writer_handles_control_characters(tmp_path: Path):
    """RED test: control characters in cmd must be escaped so json.loads parses the line."""
    import os

    subprocess.run(["git", "init", "--quiet"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.email", "t@e.x"], cwd=str(tmp_path), check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=str(tmp_path), check=True)

    cmd_with_ctrl = "echo \x01 \x1b \x07"

    env = dict(os.environ)
    env["CMD_VAL"] = cmd_with_ctrl
    subprocess.run(
        [
            "bash",
            "-c",
            f'. "{SH}" && ai_hats_journal_bypass hatch SHELL_VAR "$CMD_VAL" "session-1"',
        ],
        cwd=str(tmp_path),
        check=True,
        capture_output=True,
        env=env,
    )

    raw_content = (tmp_path / ".git/ai-hats/bypasses.jsonl").read_text()
    lines = raw_content.splitlines()
    assert len(lines) == 1, f"Expected 1 line in JSONL, got {len(lines)}. Raw:\n{raw_content}"

    shell_entry = json.loads(lines[0])
    assert shell_entry["cmd"] == cmd_with_ctrl
