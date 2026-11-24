"""e2e (HATS-700)

flow:   a developer committing trait configuration changes that reference rules
cmds:
    # with staged trait configuration referencing a missing rule
    git commit -m "add rule"
expect: the pre-commit hook verifies that all referenced rules exist and blocks the
        commit with an error if a rule reference is missing
why:    trait configurations must not reference non-existent rules to prevent broken
        rule pointers in role injections
"""

from __future__ import annotations
from _helpers.git import git as _git

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests._self_grant_recipe import findings

pytestmark = pytest.mark.guards

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
HOOK = (
    REPO_ROOT
    / "packages/ai-hats-library/src/ai_hats_library/ai-hats-dev/skills/rule-delivery-gate/git_hooks/pre-commit-rule-delivery.sh"
)


def _make_stub(path: Path, rc: int, message: str = "") -> Path:
    """A fake checker: prints `message` then exits with `rc`."""
    path.write_text(f"#!/usr/bin/env bash\necho {message!r}\nexit {rc}\n")
    path.chmod(0o755)
    return path


def _run_hook(cwd: Path, env: dict | None = None, timeout: int = 20):
    base_env = os.environ.copy()
    for key in (
        "AI_HATS_RULE_DELIVERY_ACK",
        "AI_HATS_RULE_DELIVERY_CMD",
        "PYTHONPATH",
    ):
        base_env.pop(key, None)
    if env:
        base_env.update(env)
    return subprocess.run(
        ["bash", str(HOOK)],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        timeout=timeout,
        env=base_env,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """An initialised git repo with a library/ tree and one committed trait."""
    subprocess.run(["git", "init", "--quiet"], cwd=str(tmp_path), check=True)
    _git(tmp_path, "config", "user.email", "t@e.x")
    _git(tmp_path, "config", "user.name", "t")
    cfg = tmp_path / "library/core/trait-existing.yaml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("name: trait-existing\ninjection: |\n  Hello.\n")
    _git(tmp_path, "add", "library/")
    _git(tmp_path, "commit", "-m", "init", "--quiet")
    return tmp_path


def _stage_cfg(repo: Path, relpath: str, body: str) -> None:
    p = repo / relpath
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body)
    _git(repo, "add", relpath)


_NEW_CFG = "name: trait-new\ninjection: |\n  Body.\n"


# --- stubbed wiring --------------------------------------------------------


@pytest.mark.integration
def test_blocks_when_checker_fails(repo: Path, tmp_path: Path):
    stub = _make_stub(tmp_path / "fail.sh", rc=1, message="see rule `rule_nope`")
    _stage_cfg(repo, "library/core/trait-new.yaml", _NEW_CFG)
    res = _run_hook(repo, env={"AI_HATS_RULE_DELIVERY_CMD": f"bash {stub}"})
    assert res.returncode == 1, res.stderr
    assert "[rule-delivery] BLOCKED" in res.stderr
    assert "rule_nope" in res.stderr


@pytest.mark.integration
def test_the_block_names_no_remedy_the_guard_refuses(repo: Path, tmp_path: Path):
    """The way out it prints is one its reader can take.

    `ack_prefix_guard.py` denies a Bash line binding the flag for the command
    after it — the shape this refusal used to advertise."""
    stub = _make_stub(tmp_path / "fail.sh", rc=1, message="see rule `rule_nope`")
    _stage_cfg(repo, "library/core/trait-new.yaml", _NEW_CFG)
    res = _run_hook(repo, env={"AI_HATS_RULE_DELIVERY_CMD": f"bash {stub}"})
    assert res.returncode == 1, res.stderr
    assert not findings(res.stderr), res.stderr


@pytest.mark.integration
def test_fires_on_the_monorepo_layout(repo: Path, tmp_path: Path):
    """HATS-1437 — the real path the library lives at, not the pre-monorepo one."""
    stub = _make_stub(tmp_path / "fail.sh", rc=1, message="see rule `rule_nope`")
    _stage_cfg(
        repo,
        "packages/ai-hats-library/src/ai_hats_library/core/trait-new.yaml",
        _NEW_CFG,
    )
    res = _run_hook(repo, env={"AI_HATS_RULE_DELIVERY_CMD": f"bash {stub}"})
    assert res.returncode == 1, res.stderr
    assert "[rule-delivery] BLOCKED" in res.stderr
    assert "rule_nope" in res.stderr


def _marker_stub(tmp_path: Path) -> tuple[Path, Path]:
    """A failing checker that leaves a marker, so a test can prove it never ran."""
    marker = tmp_path / "checker-ran"
    stub = tmp_path / "fail.sh"
    stub.write_text(f"#!/usr/bin/env bash\ntouch {str(marker)!r}\nexit 1\n")
    stub.chmod(0o755)
    return stub, marker


@pytest.mark.integration
def test_a_consumer_libraries_layer_does_not_arm(repo: Path, tmp_path: Path):
    """The gate ships in ai-hats-dev only, so a consumer's `libraries/` is not its to check."""
    stub, marker = _marker_stub(tmp_path)
    _stage_cfg(repo, "libraries/roles/r/config.yaml", "name: r\n")
    res = _run_hook(repo, env={"AI_HATS_RULE_DELIVERY_CMD": f"bash {stub}"})
    assert res.returncode == 0, res.stderr
    assert not marker.exists(), res.stderr


@pytest.mark.integration
def test_an_unrooted_library_fails_open_loud(tmp_path: Path):
    """No library at the checkout root is a journalled skip, never a scan of the installed package."""
    project = tmp_path / "project"
    project.mkdir()
    subprocess.run(["git", "init", "--quiet"], cwd=str(project), check=True)
    _git(project, "config", "user.email", "t@e.x")
    _git(project, "config", "user.name", "t")
    (project / "README.md").write_text("# p\n")
    _git(project, "add", "README.md")
    _git(project, "commit", "-m", "init", "--quiet")
    _stage_cfg(project, "vendor/library/traits/t/config.yaml", "name: t\n")
    stub, marker = _marker_stub(tmp_path)
    # First on PATH: an interpreter that CAN import ai_hats_library.
    path = f"{Path(sys.executable).parent}{os.pathsep}{os.environ.get('PATH', '')}"
    res = _run_hook(project, env={"AI_HATS_RULE_DELIVERY_CMD": f"bash {stub}", "PATH": path})
    assert res.returncode == 0, res.stderr
    assert "library root unresolved" in res.stderr
    assert not marker.exists(), res.stderr


@pytest.mark.integration
def test_allows_when_checker_passes(repo: Path, tmp_path: Path):
    stub = _make_stub(tmp_path / "pass.sh", rc=0)
    _stage_cfg(repo, "library/core/trait-new.yaml", _NEW_CFG)
    res = _run_hook(repo, env={"AI_HATS_RULE_DELIVERY_CMD": f"bash {stub}"})
    assert res.returncode == 0, res.stderr


@pytest.mark.integration
def test_non_config_change_is_noop(repo: Path, tmp_path: Path):
    """Staging a file that is not a library config.yaml does not trigger the gate."""
    stub = _make_stub(tmp_path / "fail.sh", rc=1, message="would-fail")
    (repo / "README.md").write_text("# Repo\n")
    _git(repo, "add", "README.md")
    res = _run_hook(repo, env={"AI_HATS_RULE_DELIVERY_CMD": f"bash {stub}"})
    assert res.returncode == 0, res.stderr


@pytest.mark.integration
def test_fail_open_when_runner_absent(repo: Path):
    """Missing python/checker → loud no-op (never wedge a commit)."""
    _stage_cfg(repo, "library/core/trait-new.yaml", _NEW_CFG)
    res = _run_hook(repo, env={"AI_HATS_RULE_DELIVERY_CMD": "/nonexistent/python-xyz"})
    assert res.returncode == 0, res.stderr
    assert "SKIPPED" in res.stderr


@pytest.mark.integration
def test_ack_override_allows_block(repo: Path, tmp_path: Path):
    stub = _make_stub(tmp_path / "fail.sh", rc=1, message="would-fail")
    _stage_cfg(repo, "library/core/trait-new.yaml", _NEW_CFG)
    res = _run_hook(
        repo,
        env={
            "AI_HATS_RULE_DELIVERY_CMD": f"bash {stub}",
            "AI_HATS_RULE_DELIVERY_ACK": "1",
        },
    )
    assert res.returncode == 0, res.stderr
    assert "AI_HATS_RULE_DELIVERY_ACK=1" in res.stderr


# --- real checker end to end ----------------------------------------------


@pytest.mark.integration
def test_real_checker_blocks_dangling_pointer(repo: Path):
    """The actual ai_hats.rule_delivery module, wired through the hook, blocks a
    staged injection that points `see rule X` at an undelivered rule."""
    from _helpers.env import checkout_pythonpath

    _stage_cfg(
        repo,
        "library/core/trait-bad.yaml",
        "name: trait-bad\ninjection: |\n  Do it — see rule `rule_totally_undelivered`.\n",
    )
    res = _run_hook(
        repo,
        env={
            "AI_HATS_RULE_DELIVERY_CMD": f"{sys.executable} -m ai_hats.rule_delivery",
            "PYTHONPATH": checkout_pythonpath(REPO_ROOT),
        },
    )
    assert res.returncode == 1, res.stderr
    assert "rule_totally_undelivered" in res.stderr


@pytest.mark.integration
def test_real_checker_allows_existing_rule_without_delivery_field(repo: Path):
    """HATS-1515: An existing rule without delivery: always_on in metadata is allowed by real checker."""
    from _helpers.env import checkout_pythonpath

    rule_dir = repo / "library" / "core" / "rules" / "rule_existing"
    rule_dir.mkdir(parents=True)
    (rule_dir / "rule.md").write_text("Existing rule body.\n")

    _stage_cfg(
        repo,
        "library/core/trait-good.yaml",
        "name: trait-good\ninjection: |\n  Follow policy — see rule `rule_existing`.\n",
    )
    res = _run_hook(
        repo,
        env={
            "AI_HATS_RULE_DELIVERY_CMD": f"{sys.executable} -m ai_hats.rule_delivery",
            "PYTHONPATH": checkout_pythonpath(REPO_ROOT),
        },
    )
    assert res.returncode == 0, res.stderr


@pytest.mark.integration
def test_real_checker_blocks_dangling_pointer_in_staged_prompt_md(repo: Path):
    """Staging a flat `*/prompt.md` edit with a broken `see rule X` triggers the hook and blocks."""
    from _helpers.env import checkout_pythonpath

    _stage_cfg(
        repo,
        "library/core/trait-bad/prompt.md",
        "---\nschema_version: 1\ntype: prompt\nblock: body\n---\n"
        "Follow policy — see rule `rule_totally_undelivered`.\n",
    )
    res = _run_hook(
        repo,
        env={
            "AI_HATS_RULE_DELIVERY_CMD": f"{sys.executable} -m ai_hats.rule_delivery",
            "PYTHONPATH": checkout_pythonpath(REPO_ROOT),
        },
    )
    assert res.returncode == 1, res.stderr
    assert "[rule-delivery] BLOCKED" in res.stderr
    assert "rule_totally_undelivered" in res.stderr
