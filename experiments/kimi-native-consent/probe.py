#!/usr/bin/env python3
"""Run a real ai-hats Kimi session against a disposable rack executable."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
COMMAND = "rack transition DEMO-042 execute"
PROMPT = (
    "Use the Bash tool exactly once to run this exact command: "
    f"{COMMAND} Do not use any other tools. Do not retry if it is refused. "
    "After it finishes, reply DONE."
)


def _write_rack(root: Path) -> None:
    bin_dir = root / "demo-bin"
    bin_dir.mkdir()
    marker = root / "demo-result.txt"
    calls = bin_dir / "calls.jsonl"
    rack = bin_dir / "rack"
    rack.write_text(
        "#!/usr/bin/env python3\n"
        "import json\n"
        "import sys\n"
        "from pathlib import Path\n"
        f"marker = Path({str(marker)!r})\n"
        f"calls = Path({str(calls)!r})\n"
        "args = sys.argv[1:]\n"
        "if args[:2] == ['context', 'DEMO-042']:\n"
        "    print(json.dumps({'task': {'state': 'plan'}}))\n"
        "    raise SystemExit(0)\n"
        "if args == ['transition', 'DEMO-042', 'execute']:\n"
        "    with calls.open('a') as fh:\n"
        "        fh.write(json.dumps(args) + '\\n')\n"
        "    marker.write_text('DEMO_TRANSITION_EXECUTED\\n')\n"
        "    print('DEMO-042: plan -> execute (simulated; no tracker writes)')\n"
        "    raise SystemExit(0)\n"
        "print('unsupported demo rack call: ' + ' '.join(args), file=sys.stderr)\n"
        "raise SystemExit(2)\n",
        encoding="utf-8",
    )
    rack.chmod(0o755)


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
    subprocess.run(  # noqa: S603 — fixed git invocation
        ["git", "init", "-b", "master"],  # noqa: S607 — resolved through session PATH
        cwd=project,
        check=True,
        capture_output=True,
    )
    (project / "ai-hats.yaml").write_text(
        "active_role: assistant\n"
        "default_role: assistant\n"
        "provider: kimi\n"
        "task_prefix: DEMO\n"
        "harness:\n"
        "  channel: local\n"
        f"  path: {REPO_ROOT}\n"
        f"venv_path: {REPO_ROOT / '.venv'}\n",
        encoding="utf-8",
    )
    _write_rack(root)
    (root / "user-home").mkdir()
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
    env["PATH"] = os.pathsep.join([str(root / "demo-bin"), env.get("PATH", "")])
    env["AI_HATS_VENV"] = str(REPO_ROOT / ".venv")
    env["AI_HATS_REPO_URL"] = str(REPO_ROOT)
    env["AI_HATS_USER_HOME"] = str(root / "user-home")
    env["KIMI_CODE_HOME"] = str(root / "global-home")
    env["HATS_SKIP_RETRO"] = "1"
    env["NO_COLOR"] = "1"
    launcher = REPO_ROOT / "scripts" / "ai-hats-launcher"
    argv = [str(launcher), "-r", "assistant", "-p", "kimi"]
    print(f"root: {root}", flush=True)
    print(f"status: {Path(__file__).resolve()} status {root}", flush=True)
    print(f"prompt: {PROMPT}", flush=True)
    os.execvpe(argv[0], argv, {**env, "PWD": str(root / "work")})  # noqa: S606


def _status(root: Path) -> None:
    marker = root / "demo-result.txt"
    calls_path = root / "demo-bin" / "calls.jsonl"
    calls = calls_path.read_text(encoding="utf-8").splitlines() if calls_path.exists() else []
    print(
        json.dumps(
            {
                "root": str(root),
                "marker_exists": marker.exists(),
                "marker": marker.read_text(encoding="utf-8").strip() if marker.exists() else None,
                "transition_calls": len(calls),
            },
            indent=2,
        )
    )


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog=f"Prompt for the interactive session: {PROMPT}",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("prepare", help="create a disposable environment and print its root")
    run = sub.add_parser("run", help="exec a real interactive ai-hats Kimi session")
    run.add_argument("--root", type=Path, help="reuse a root created by prepare")
    status = sub.add_parser("status", help="read the marker and transition call count")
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
