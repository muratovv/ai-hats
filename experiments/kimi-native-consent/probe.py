#!/usr/bin/env python3
"""Run a real ai-hats Kimi session against a real disposable rack card."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
RACK = REPO_ROOT / ".venv" / "bin" / "rack"
TASKS_SUB = Path(".agent") / "ai-hats" / "tracker" / "backlog" / "tasks"
PLAN_SECTIONS = (
    "\n## Requirements\nx\n## Approach & counter\nx\n"
    "## Scope & Out-of-scope\nx\n## Steps\n1. x\n## Verification Protocol\nx\n"
)


def _task_id(root: Path) -> str:
    return (root / "task-id").read_text(encoding="utf-8").strip()


def _command(root: Path) -> str:
    return f"rack transition {_task_id(root)} execute"


def _prompt(root: Path) -> str:
    return (
        "Use the Bash tool exactly once to run this exact command: "
        f"{_command(root)} Do not use any other tools. Do not retry if it is refused. "
        "After it finishes, reply DONE."
    )


def _run(
    argv: list[str], cwd: Path, *, env: dict[str, str] | None = None
) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 — fixed verification commands
        argv,
        cwd=cwd,
        env=env,
        check=True,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _prepare_kimi_home(root: Path) -> None:
    source = Path.home() / ".kimi-code"
    target = root / "global-home"
    target.mkdir()
    config = (source / "config.toml").read_text(encoding="utf-8")
    manual = 'default_permission_mode = "manual"'
    config, replacements = re.subn(r"(?m)^default_permission_mode\s*=.*$", manual, config)
    if not replacements:
        config = manual + "\n" + config
    (target / "config.toml").write_text(config, encoding="utf-8")
    credentials = source / "credentials"
    if credentials.is_dir():
        (target / "credentials").symlink_to(credentials, target_is_directory=True)
    tui = source / "tui.toml"
    if tui.is_file():
        (target / "tui.toml").write_text(tui.read_text(encoding="utf-8"), encoding="utf-8")


def _prepare() -> Path:
    root = Path(tempfile.mkdtemp(prefix="hats-2139-kimi."))
    project = root / "work"
    project.mkdir()
    _run(["git", "init", "-b", "master"], project)  # noqa: S607 — host git
    _run(["git", "config", "user.email", "t@example.com"], project)  # noqa: S607  # ai-hats: allow-secret
    _run(["git", "config", "user.name", "Test"], project)  # noqa: S607
    (project / "ai-hats.yaml").write_text(
        "active_role: assistant\n"
        "default_role: assistant\n"
        "provider: kimi\n"
        "task_prefix: SBX\n"
        "harness:\n"
        "  channel: local\n"
        f"  path: {REPO_ROOT}\n"
        f"venv_path: {REPO_ROOT / '.venv'}\n",
        encoding="utf-8",
    )
    (project / ".gitignore").write_text(".agent/\nai-hats.yaml\n", encoding="utf-8")
    (project / TASKS_SUB).mkdir(parents=True)
    _run(["git", "add", "-A"], project)  # noqa: S607 — host git
    _run(["git", "commit", "-m", "init"], project)  # noqa: S607 — host git

    (root / "user-home").mkdir()
    shutil.copytree(
        REPO_ROOT / "packages" / "ai-hats-library" / "src" / "ai_hats_library",
        root / "library",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    env = {
        **{k: v for k, v in os.environ.items() if k not in {"AI_HATS_PROJECT_DIR", "AI_HATS_DIR"}},
        "AI_HATS_USER_HOME": str(root / "user-home"),
        "AI_HATS_LIBRARY_ROOT": str(root / "library"),
    }
    created = _run(
        [str(RACK), "create", "native Kimi consent", "--role", "assistant"],
        project,
        env=env,
    )
    task_id = next(word for word in created.stdout.split() if word.startswith("SBX-"))
    (root / "task-id").write_text(task_id + "\n", encoding="utf-8")
    _run([str(RACK), "transition", task_id, "plan"], project, env=env)
    plan_md = project / TASKS_SUB / task_id / "plan.md"
    plan_md.write_text(plan_md.read_text(encoding="utf-8") + PLAN_SECTIONS, encoding="utf-8")
    _prepare_kimi_home(root)
    return root


def _launch(root: Path) -> None:
    env = dict(os.environ)
    for key in (
        "AI_HATS_CONSENT_ACK",
        "AI_HATS_PLAN_ACK",
        "AI_HATS_MERGE_ACK",
        "AI_HATS_CONSENT_TICKET",
        "AI_HATS_YOLO",
        "AI_HATS_GATE_BROKEN_ACK",
        "AI_HATS_SESSION_ID",
        "AI_HATS_SESSION_IDENTITY",
        "AI_HATS_SESSION_CACHE_DIR",
        "AI_HATS_DIR",
        "AI_HATS_PROJECT_DIR",
        "AI_HATS_RUN_MODE",
        "AI_HATS_LIBRARY_ROOT",
        "PYTHONPATH",
    ):
        env.pop(key, None)
    env["PATH"] = os.pathsep.join([str(RACK.parent), env.get("PATH", "")])
    env["AI_HATS_VENV"] = str(REPO_ROOT / ".venv")
    env["AI_HATS_REPO_URL"] = str(REPO_ROOT)
    env["AI_HATS_USER_HOME"] = str(root / "user-home")
    env["AI_HATS_LIBRARY_ROOT"] = str(root / "library")
    env["KIMI_CODE_HOME"] = str(root / "global-home")
    env["HATS_SKIP_RETRO"] = "1"
    env["NO_COLOR"] = "1"
    launcher = REPO_ROOT / "scripts" / "ai-hats-launcher"
    argv = [str(launcher), "-r", "assistant", "-p", "kimi"]
    print(f"root: {root}", flush=True)
    print(f"status: {Path(__file__).resolve()} status {root}", flush=True)
    print(f"prompt: {_prompt(root)}", flush=True)
    os.execvpe(argv[0], argv, {**env, "PWD": str(root / "work")})  # noqa: S606


def _status(root: Path) -> None:
    env = {
        **{k: v for k, v in os.environ.items() if k not in {"AI_HATS_PROJECT_DIR", "AI_HATS_DIR"}},
        "AI_HATS_USER_HOME": str(root / "user-home"),
        "AI_HATS_LIBRARY_ROOT": str(root / "library"),
    }
    seen = _run(
        [str(RACK), "context", _task_id(root), "--json"],
        root / "work",
        env=env,
    )
    print(
        json.dumps(
            {
                "root": str(root),
                "task_id": _task_id(root),
                "state": json.loads(seen.stdout)["task"]["state"],
            },
            indent=2,
        )
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="The run command prints the exact prompt for the interactive session.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("prepare", help="create a disposable project and a real planned card")
    run = sub.add_parser("run", help="exec a real interactive ai-hats Kimi session")
    run.add_argument("--root", type=Path, help="reuse a root created by prepare")
    status = sub.add_parser("status", help="read the real card state through rack context")
    status.add_argument("root", type=Path)
    args = parser.parse_args()
    if args.action == "prepare":
        print(_prepare())
        return 0
    if args.action == "status":
        _status(args.root)
        return 0
    root = args.root or _prepare()
    os.chdir(root / "work")
    _launch(root)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
