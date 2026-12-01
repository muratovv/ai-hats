#!/usr/bin/env python3
"""HATS-857/HATS-889 — worktree-isolation PreToolUse gate. Denies on trigger, fails open.

Hard-deny an Edit/Write to a code/config file or library Markdown in any MAIN checkout
instead of a worktree (main-checkout edits collide, HATS-526; a nudge here was ignored,
PROX-375). A triggering,
non-gitignored file in MAIN -> exit 0 + permissionDecision "deny" (binds headless too,
unlike "ask"); else exit 0 silent. Recovery + discipline: SKILL.md. Kill switch:
AI_HATS_WT_GATE_OFF=1. Stdlib-only (system python3 via shebang, inline git). Zero egress.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
_HOOK_LIB = os.environ.get("AI_HATS_HOOK_LIB")
if _HOOK_LIB:
    sys.path.insert(0, _HOOK_LIB)
else:
    for _p in _HERE.parents:
        for _cand in (_p / "hooks" / "_lib", _p / "hooks"):
            if (_cand / "bypass_journal.py").is_file():
                sys.path.insert(0, str(_cand))
                break
        else:
            continue
        break
try:
    from bypass_journal import journal_bypass, journal_catch
except ImportError:  # helper absent -> say so; never skip quietly

    def journal_bypass(kind: str, reason: str, **_kw) -> bool:
        print(
            f"[bypass-journal] NOT RECORDED ({kind}: {reason}) — bypass_journal.py missing",
            file=sys.stderr,
        )
        return False

    def journal_catch(rule: str, verdict: str, **_kw) -> bool:
        print(
            f"[catch-journal] NOT RECORDED ({rule}: {verdict}) — bypass_journal.py missing",
            file=sys.stderr,
        )
        return False


_KILL_SWITCH = "AI_HATS_WT_GATE_OFF"
_EXTS_ENV = "AI_HATS_WT_GATE_EXTS"
_EXTS_FILENAME = "code_extensions.json"

# Embedded mirror of ``code_extensions.json`` — the last resort when the file
# shipped beside this script is unreadable. Keep in sync with the JSON (asserted
# by tests/test_wt_gate_wiring.py).
_DEFAULT_LANGS = {
    "python": (".py", ".pyi", ".pyx"),
    "shell": (".sh", ".bash", ".zsh"),
    "go": (".go",),
    "rust": (".rs",),
    "ruby": (".rb",),
    "javascript": (".js", ".jsx", ".mjs", ".cjs"),
    "typescript": (".ts", ".tsx"),
    "web": (".vue", ".svelte"),
    "jvm": (".java", ".kt", ".scala", ".groovy"),
    "c_cpp": (".c", ".h", ".cc", ".cpp", ".hpp", ".cxx"),
    "csharp": (".cs",),
    "php": (".php",),
    "swift": (".swift",),
    "lua": (".lua",),
    "perl": (".pl", ".pm"),
    "elixir": (".ex", ".exs"),
    "clojure": (".clj", ".cljs"),
    "dart": (".dart",),
    "config": (".yaml", ".yml", ".toml", ".json", ".ini", ".cfg", ".env"),
}


def _deny_reason(repo: Path) -> str:
    return (
        "GUARDRAIL (worktree-isolation): blocked — code/config or library-doc edit in the "
        f"MAIN checkout. Run `cd {repo} && ai-hats wt create task/hats-NNN`, then edit "
        "inside the linked worktree."
    )


def _read_exts_json(path: Path) -> frozenset[str] | None:
    """Parse a ``{language: [".ext", ...]}`` map into a flat extension set.

    Non-list values (e.g. the ``_comment`` key) are ignored. Returns None on any
    read/parse error or an empty result, so the caller falls through to the next
    source."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    exts = {
        e
        for v in data.values()
        if isinstance(v, list)
        for e in v
        if isinstance(e, str) and e.startswith(".")
    }
    return frozenset(exts) or None


def _load_extensions() -> frozenset[str]:
    """Triggering extensions: the env override, else the JSON shipped beside this
    script — the session mirrors a skill whole, so that copy is the one the
    project's own override produced (HATS-1268). Falling back to the embedded
    defaults is a degraded verdict, so it is recorded (HATS-1829)."""
    candidates: list[Path] = []
    env = os.environ.get(_EXTS_ENV)
    if env:
        candidates.append(Path(env).expanduser())
    candidates.append(Path(__file__).resolve().parent / _EXTS_FILENAME)
    for path in candidates:
        exts = _read_exts_json(path)
        if exts:
            return exts
    journal_bypass(
        "degraded",
        f"no readable {_EXTS_FILENAME} — deciding on _DEFAULT_LANGS",
        hook="wt_gate.py",
    )
    return frozenset(e for exts in _DEFAULT_LANGS.values() for e in exts)


def _nearest_existing_dir(file_path: str) -> str | None:
    """The file's parent walked up to the nearest existing ancestor (a Write may
    target a not-yet-created file/dir). None if nothing resolvable."""
    try:
        d = Path(file_path).expanduser().parent
    except (OSError, ValueError):
        return None
    while not d.exists() and d != d.parent:
        d = d.parent
    return str(d) if d.exists() else None


def _git_info(directory: str) -> tuple[str, Path | None]:
    """Classify `directory` as ('main'|'linked'|'nongit', common_dir).

    One ``git rev-parse`` (HATS-490): 'main' iff a git work tree whose
    --git-dir == --git-common-dir; 'linked' iff they differ; 'nongit' on any
    error (fail-safe). The resolved --git-common-dir locates the main checkout for
    the recovery recipe. Mirrors WorktreeManager.is_inside_linked_worktree inline
    because the hook runs under the system interpreter without ai_hats."""
    try:
        result = subprocess.run(
            [  # noqa: S607
                "git",
                "rev-parse",
                "--path-format=absolute",
                "--git-dir",
                "--git-common-dir",
            ],
            cwd=directory,
            capture_output=True,
            text=True,
            check=True,
            timeout=5,
        )
    except (subprocess.SubprocessError, OSError):
        return ("nongit", None)
    lines = [ln for ln in result.stdout.splitlines() if ln.strip()]
    if len(lines) != 2:
        return ("nongit", None)
    git_dir, common_dir = lines
    common = Path(common_dir).resolve()
    loc = "linked" if Path(git_dir).resolve() != common else "main"
    return (loc, common)


def _is_git_ignored(file_path: str, directory: str) -> bool:
    """True iff git ignores ``file_path``. Gitignored files (``.agent/`` tracker,
    ``.claude/``, ``ai-hats.yaml``, ``.venv/`` ...) are not version-controlled source,
    so a main-checkout edit of one cannot cause the cross-worktree collision the gate
    prevents — and tracker/config edits are *required* from the main repo (HATS-889).
    Fail-open: any git error -> True (treat as ignored -> silent), matching the hook's
    overall fail-open stance."""
    try:
        result = subprocess.run(  # noqa: S603
            ["git", "check-ignore", "-q", "--", file_path],  # noqa: S607
            cwd=directory,
            capture_output=True,
            timeout=5,
        )
    except (subprocess.SubprocessError, OSError):
        return True
    return result.returncode != 1  # 0 = ignored; 1 = not ignored; other = fail-open


def main() -> int:
    if os.environ.get(_KILL_SWITCH) == "1":
        journal_bypass("hatch", _KILL_SWITCH, hook="wt_gate.py")
        return 0

    try:
        payload = json.loads(sys.stdin.read())
    except Exception as exc:
        # Fail-open, but recorded (HATS-1373).
        journal_bypass("fail-open", f"unparsable payload: {exc!r}", hook="wt_gate.py")
        return 0

    # One dialect: the surface's bridge translates before spawning this
    # (`ai_hats.surfaces.agy.claude_hook_adapter`, HATS-1776).
    tool_input = payload.get("tool_input") or {}

    file_path = tool_input.get("file_path") or tool_input.get("path") or ""
    if not file_path:
        return 0

    directory = _nearest_existing_dir(file_path)
    if directory is None:
        return 0  # unresolvable path -> silent
    location, file_common = _git_info(directory)
    if location != "main":
        return 0  # non-git path or already inside a linked worktree -> silent
    if file_common is None:
        return 0

    path = Path(file_path)
    if path.suffix not in _load_extensions() and not (
        path.suffix == ".md" and any(part in {"library", "libraries"} for part in path.parts)
    ):
        return 0  # docs / non-triggering file -> silent

    if _is_git_ignored(file_path, directory):
        return 0  # gitignored tracker/runtime/config (.agent/, ai-hats.yaml) -> silent

    journal_catch("worktree-isolation", "deny", hook="wt_gate.py", cmd=file_path)
    print(
        json.dumps(
            {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": _deny_reason(file_common.parent),
                }
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
