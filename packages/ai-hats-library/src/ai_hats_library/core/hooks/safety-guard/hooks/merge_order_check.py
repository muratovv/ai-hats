#!/usr/bin/env python3
"""Guard merge order at wt:pre-merge and rack's ->review edge.

A task branch merges only after its card enters review or done. A card cannot
enter review after its branch was already merged into the base recorded at
worktree creation. Both checks fail closed: exit 2 and the reason on stdout.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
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
    from bypass_journal import journal_catch
except ImportError:

    def journal_catch(rule: str, verdict: str, **_kw: object) -> bool:
        print(
            f"[catch-journal] NOT RECORDED ({rule}: {verdict}) — bypass_journal.py missing",
            file=sys.stderr,
        )
        return False


POINT = os.environ.get("AI_HATS_HOOK_POINT", "")
PROJECT_DIR = Path(os.environ.get("AI_HATS_PROJECT_DIR") or os.getcwd())


@dataclass(frozen=True)
class CardResolution:
    state: str
    project: str = ""


class Refusal(Exception):
    pass


def _run(argv: list[str]) -> subprocess.CompletedProcess[str] | None:
    try:
        return subprocess.run(  # noqa: S603 — argv is never interpreted by a shell
            argv,
            cwd=PROJECT_DIR,
            capture_output=True,
            text=True,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _git(*args: str) -> subprocess.CompletedProcess[str] | None:
    git = shutil.which("git")
    return _run([git, *args]) if git else None


def _git_output(*args: str) -> str:
    result = _git(*args)
    return result.stdout.strip() if result and result.returncode == 0 else ""


def _git_success(*args: str) -> bool:
    result = _git(*args)
    return bool(result and result.returncode == 0)


def _rack_json(*args: str) -> object | None:
    rack = shutil.which("rack")
    if not rack:
        return None
    result = _run([rack, *args])
    if not result or result.returncode != 0:
        return None
    try:
        return json.loads(result.stdout)
    except (json.JSONDecodeError, TypeError):
        return None


def _task_id_from_branch(branch: str) -> str:
    match = re.fullmatch(r"task/([A-Za-z]*-[0-9]*)", branch)
    return match.group(1).upper() if match else ""


def _local_card_state(card_id: str) -> CardResolution | None:
    data = _rack_json("context", card_id, "--json")
    if not isinstance(data, dict) or not isinstance(data.get("task"), dict):
        return None
    state = data["task"].get("state")
    return CardResolution(state) if isinstance(state, str) and state else None


def _registered_card_resolution(card_id: str) -> CardResolution | None:
    data = _rack_json("ls", "--projects", "all", "--grep", f"id:{card_id}", "--all", "--json")
    if not isinstance(data, dict) or not isinstance(data.get("tasks"), list):
        return None
    rows = [row for row in data["tasks"] if isinstance(row, dict) and row.get("id") == card_id]
    if len(rows) != 1:
        return None
    state = rows[0].get("state")
    project = rows[0].get("project")
    if not isinstance(state, str) or not state:
        return None
    return CardResolution(state, project if isinstance(project, str) else "")


def _card_resolution(card_id: str) -> CardResolution | None:
    return _local_card_state(card_id) or _registered_card_resolution(card_id)


def _recorded_base(branch: str) -> str:
    key = branch.replace("/", "-")
    tasks_dir = os.environ.get("AI_HATS_TASKS_DIR", "")
    if tasks_dir:
        hats_dir = Path(tasks_dir).parent.parent.parent
        state_path = hats_dir / "sessions" / "worktrees" / f"{key}.json"
    else:
        state_path = PROJECT_DIR / ".agent/ai-hats/sessions/worktrees" / f"{key}.json"
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    base = data.get("original_branch") if isinstance(data, dict) else None
    return base if isinstance(base, str) else ""


def _pre_merge() -> int:
    branch = os.environ.get("AI_HATS_BRANCH_NAME", "")
    card_id = _task_id_from_branch(branch)
    if not card_id:
        return 0
    resolution = _card_resolution(card_id)
    if resolution is None:
        raise Refusal(
            f"cannot read card {card_id}'s state (rack missing or lookup failed) — "
            "a merge whose timing cannot be verified does not happen (fail-closed, ADR-0019 D4)."
        )
    if resolution.state in {"review", "done"}:
        return 0
    reason = f"card {card_id} is in '{resolution.state}'"
    if resolution.project:
        reason += f" in project '{resolution.project}'"
    raise Refusal(
        f"{reason} — merging {branch} into the base branch is only open on the review road "
        "(review → done). A merge now would blind the supervisor's review diff: merge-base "
        "becomes the branch tip and the diff is empty by construction (PROX-619)."
    )


def _review_edge() -> int:
    card_id = os.environ.get("AI_HATS_TASK_ID", "")
    if not card_id:
        raise Refusal(
            "no AI_HATS_TASK_ID in the hook envelope — cannot verify the review diff is alive "
            "(fail-closed)."
        )
    branch = f"task/{card_id.lower()}"
    if not _git_success("rev-parse", "--is-inside-work-tree"):
        return 0
    if not _git_success("show-ref", "--verify", "--quiet", f"refs/heads/{branch}"):
        return 0

    base = _recorded_base(branch)
    if not base or not _git_success("show-ref", "--verify", "--quiet", f"refs/heads/{base}"):
        raise Refusal(
            f"cannot read the base branch recorded for {branch} (worktree state missing or its "
            "original_branch is not a branch) — a review whose diff cannot be verified does not "
            "open (fail-closed)."
        )
    tip = _git_output("rev-parse", f"refs/heads/{branch}")
    merges = _git_output("log", "--merges", "--format=%P", base)
    # Containment also matches a branch without commits; a non-first parent names a real merge.
    if any(tip and tip in line.split()[1:] for line in merges.splitlines()):
        raise Refusal(
            f"{branch} was already merged into {base} — the review diff vs merge-base is empty "
            "by construction (PROX-619). The card cannot enter review blind; un-merge (or rebase "
            f"the branch onto {base} with new changes) first."
        )
    return 0


def main() -> int:
    try:
        if "pre-merge" in POINT:
            return _pre_merge()
        if "->review" in POINT:
            return _review_edge()
        raise Refusal(
            f"unknown hook point '{POINT}' — this check is bound at wt:pre-merge and ->review; "
            "anywhere else is a misconfigured binding (fail-closed)."
        )
    except Refusal as exc:
        print(f"merge-order check: REFUSED — {exc}")
        journal_catch(
            "merge-order",
            POINT,
            hook=Path(__file__).name,
            cmd=str(exc),
            hook_path=str(__file__),
        )
        return 2


if __name__ == "__main__":
    sys.exit(main())
