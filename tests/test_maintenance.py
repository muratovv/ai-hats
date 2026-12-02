"""Unit tests for ``cli.maintenance`` helpers (HATS-398, HATS-400).

- ``_get_changelog`` (HATS-766): reads the public GitHub Commits API and
  returns recent commits formatted for the ``Recent changes`` block of
  ``ai-hats self update``. The contract: hide merge commits, keep
  conventional-commit titles, fail soft to "" on any network/JSON error.
- ``update`` subprocess-bump control flow (HATS-400): when the version
  on disk changes, auto-bump runs in a fresh interpreter so newly
  installed code (migrations, healer, etc.) activates without a second
  user invocation.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from importlib.metadata import PackageNotFoundError
from pathlib import Path
from unittest.mock import MagicMock, patch

from ai_hats_core.layout import ProjectLayout

import pytest
from click.testing import CliRunner

from ai_hats.cli.maintenance import (
    DOWNGRADE_REFUSAL_EXIT_CODE,
    _format_install_source,
    _get_changelog,
    _invalidate_update_cache,
    _probe_remote_state,
    update,
)
from ai_hats.constants import ENV_AI_HATS_INIT_SRC, ENV_REPO_URL
from ai_hats.models import ProjectConfigError
from ai_hats.paths import PROJECT_CONFIG
from ai_hats.update_check.cache import CacheEntry, cache_path, write_cache
from datetime import datetime, timezone


def _project_value(root):
    """A real Project anchored at the fixture dir — the factory is patched, the types are not."""
    from ai_hats.config.project import ProjectConfig
    from ai_hats.project import Project
    from ai_hats_core.layout import ProjectLayout

    layout = ProjectLayout.at(root)
    return Project(
        layout=layout, config=ProjectConfig(), venv=layout.default_venv, library_paths=()
    )


@pytest.fixture(autouse=True)
def _uv_on_path(monkeypatch):
    """Keep mocked uv subprocess tests independent of host PATH."""
    import shutil

    real_which = shutil.which
    monkeypatch.setattr(
        shutil,
        "which",
        lambda name, *a, **k: "/usr/bin/uv" if name == "uv" else real_which(name, *a, **k),
    )


def _seed_update_cache(project: Path) -> Path:
    """Write a minimal update-check cache and return its path."""
    write_cache(
        ProjectLayout.at(project).cache,
        CacheEntry(
            checked_at=datetime.now(timezone.utc),
            installed_sha="a" * 40,
            latest_sha="b" * 40,
            remote_url="https://example.git",
            behind=5,
            ahead=0,
        ),
    )
    return cache_path(ProjectLayout.at(project).cache)


# ---------- _invalidate_update_cache (HATS-781) ----------


def test_invalidate_update_cache_removes_file(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV_AI_HATS_DIR, str(tmp_path / "ai-hats-data"))
    p = _seed_update_cache(tmp_path)
    assert p.exists()
    _invalidate_update_cache(ProjectLayout.at(tmp_path).cache)
    assert not p.exists()


def test_invalidate_update_cache_idempotent_when_missing(tmp_path, monkeypatch):
    monkeypatch.setenv(ENV_AI_HATS_DIR, str(tmp_path / "ai-hats-data"))
    # No cache written — must not raise.
    _invalidate_update_cache(ProjectLayout.at(tmp_path).cache)
    _invalidate_update_cache(ProjectLayout.at(tmp_path).cache)


# ---------- degrade on missing update_check (HATS-987) ----------
# Stubbing the submodule to None makes the lazy `from ..update_check.* import`
# raise ImportError — the defensive wrap must swallow it, never brick self update.


def test_invalidate_update_cache_survives_missing_update_check(tmp_path, monkeypatch):
    # Runs post-install in the old interpreter; a missing cache module must
    # degrade to no-op, not raise (fail-under-revert: without the ImportError
    # wrap this raises ModuleNotFoundError on an already-successful update).
    monkeypatch.setitem(sys.modules, "ai_hats.update_check.cache", None)
    _invalidate_update_cache(ProjectLayout.at(tmp_path).cache)


def test_probe_remote_state_none_on_missing_update_check(tmp_path, monkeypatch):
    # The edge ahead/behind probe degrades to None (→ guard inactive → proceed)
    # rather than crashing when update_check is gone.
    monkeypatch.setitem(sys.modules, "ai_hats.update_check.checker", None)
    assert (
        _probe_remote_state(ProjectLayout.at(tmp_path), remote_url="https://x/y.git", ref="HEAD")
        is None
    )


# ---------- _format_install_source (HATS-779) ----------
#
# The `data is None` branch (no PEP 610 direct_url.json) must distinguish a
# released-wheel / stable PyPI install (installed BY NAME from an index — pip/uv
# write no direct_url.json) from ai-hats not being installed at all. The
# disambiguator is the package's own dist metadata. Other branches need
# direct_url.json present and are covered alongside as regression anchors (the
# function had no unit test before HATS-779).


def test_format_install_source_stable_pypi_when_no_direct_url_but_installed():
    with (
        patch("ai_hats.cli.maintenance._read_direct_url", return_value=None),
        patch("ai_hats.cli.maintenance.distribution", return_value=MagicMock()),
    ):
        assert _format_install_source() == "stable @ PyPI"


def test_format_install_source_unknown_when_not_installed():
    with (
        patch("ai_hats.cli.maintenance._read_direct_url", return_value=None),
        patch(
            "ai_hats.cli.maintenance.distribution",
            side_effect=PackageNotFoundError("ai-hats"),
        ),
    ):
        assert _format_install_source() == "(unknown — direct_url.json missing)"


def test_format_install_source_editable():
    data = {"url": "file:///repo", "dir_info": {"editable": True}}
    with patch("ai_hats.cli.maintenance._read_direct_url", return_value=data):
        assert _format_install_source() == "editable @ file:///repo"


def test_format_install_source_git_and_pinned():
    pinned = {
        "url": "git+https://x",
        "vcs_info": {"commit_id": "abcdef1234567", "requested_revision": "v1.2.3"},
    }
    plain = {
        "url": "git+https://x",
        "vcs_info": {"commit_id": "abcdef1234567", "requested_revision": "HEAD"},
    }
    with patch("ai_hats.cli.maintenance._read_direct_url", return_value=pinned):
        assert _format_install_source() == "pinned @ v1.2.3 → abcdef1"
    with patch("ai_hats.cli.maintenance._read_direct_url", return_value=plain):
        assert _format_install_source() == "git @ HEAD → abcdef1"


def test_format_install_source_installed_archive_with_direct_url():
    # Wheel FILE / local-path install: direct_url.json present, no editable/vcs.
    data = {"url": "file:///tmp/ai_hats-1.0-py3-none-any.whl", "archive_info": {}}
    with patch("ai_hats.cli.maintenance._read_direct_url", return_value=data):
        assert _format_install_source() == ("installed @ file:///tmp/ai_hats-1.0-py3-none-any.whl")


def _make_completed(args, *, returncode: int, stdout: str = "", stderr: str = ""):
    """Build a ``CompletedProcess`` for ``subprocess.run`` mock."""
    return subprocess.CompletedProcess(
        args=args,
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


def _commit(sha: str, message: str, *, merge: bool = False) -> dict:
    """A GitHub Commits-API entry (the subset ``_get_changelog`` reads)."""
    return {
        "sha": sha,
        "parents": [{}, {}] if merge else [{}],
        "commit": {"message": message},
    }


def _fake_urlopen(payload):
    """Context-manager stand-in for ``urllib.request.urlopen`` returning ``payload`` as JSON."""
    body = json.dumps(payload).encode("utf-8")

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return body

    return _Resp()


def test_get_changelog_filters_merge_commits() -> None:
    """Merge commits (``parents`` > 1) are dropped — matches the old ``--no-merges``."""
    payload = [
        _commit("aaaaaaa000", "Merge branch 'task/hats-1'", merge=True),
        _commit("bbbbbbb111", "fix(x): real work\n\nbody ignored"),
    ]
    with patch("urllib.request.urlopen", return_value=_fake_urlopen(payload)):
        out = _get_changelog()
    assert out.splitlines() == ["bbbbbbb fix(x): real work"]  # sha[:7], subject line only
    assert "Merge branch" not in out


def test_get_changelog_returns_formatted_lines() -> None:
    """Success → ``<sha[:7]> <subject>`` per non-merge commit, first message line only."""
    payload = [
        _commit("1234567abc", "fix(self-bump): y"),
        _commit("89abcde000", "feat(x): z\ntrailer dropped"),
    ]
    with patch("urllib.request.urlopen", return_value=_fake_urlopen(payload)):
        out = _get_changelog()
    assert out.splitlines() == ["1234567 fix(self-bump): y", "89abcde feat(x): z"]


def test_get_changelog_caps_at_seven() -> None:
    """Over-fetch (15) but render at most 7 non-merge lines."""
    payload = [_commit(f"{i:040x}", f"feat: commit {i}") for i in range(15)]
    with patch("urllib.request.urlopen", return_value=_fake_urlopen(payload)):
        out = _get_changelog()
    assert len(out.splitlines()) == 7


def test_get_changelog_empty_on_http_error() -> None:
    """A 403 (anonymous rate-limit) or any HTTP error fails soft to ""."""
    import urllib.error

    err = urllib.error.HTTPError("u", 403, "rate limited", {}, None)
    with patch("urllib.request.urlopen", side_effect=err):
        assert _get_changelog() == ""


def test_get_changelog_empty_on_urlerror() -> None:
    """Offline / DNS / timeout (URLError) fails soft to "", never raises."""
    import urllib.error

    with patch("urllib.request.urlopen", side_effect=urllib.error.URLError("offline")):
        assert _get_changelog() == ""


def test_get_changelog_empty_on_malformed_json() -> None:
    """A non-JSON body (e.g. an HTML error page) fails soft to ""."""

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self):
            return b"<!doctype html>not json"

    with patch("urllib.request.urlopen", return_value=_Resp()):
        assert _get_changelog() == ""


def test_get_changelog_empty_on_non_list_payload() -> None:
    """A dict error payload (e.g. ``{"message": "Not Found"}``) yields ""."""
    with patch("urllib.request.urlopen", return_value=_fake_urlopen({"message": "Not Found"})):
        assert _get_changelog() == ""


# ---------- HATS-400: subprocess-bump on version change ----------


def _setup_update_test_env(tmp_path: Path) -> Path:
    """Seed a minimal project with active role so ``update`` reaches step 5."""
    project = tmp_path / "proj"
    project.mkdir()
    (project / PROJECT_CONFIG).write_text(
        "schema_version: 4\n"
        "provider: claude\n"
        "ai_hats_dir: .agent/ai-hats\n"
        "active_role: assistant\ndefault_role: assistant\n"
        # HATS-764: pin edge so these command-level update tests exercise the
        # git ahead/diverged guard + legacy in-place path (behaviourally the
        # pre-channel default). stable/local routing is covered by dedicated
        # unit + e2e tests.
        "harness:\n"
        "  channel: edge\n"
    )
    return project


def test_update_runs_bump_in_subprocess_when_version_changed(tmp_path: Path) -> None:
    """When ``new_version != old_version``, bump runs in fresh interpreter.

    Contract: ``subprocess.run`` is called with
    ``[sys.executable, "-m", "ai_hats._bump_internal"]`` and cwd = project_dir.
    HATS-470: entry-point moved from ``ai-hats self bump`` (CLI command
    removed) to the hidden ``_bump_internal`` module.
    """
    project = _setup_update_test_env(tmp_path)
    captured_calls: list[tuple] = []

    def fake_run(args, **kwargs):
        captured_calls.append((tuple(args), kwargs))
        # First call: pip install — succeed
        # Second call: verify — succeed
        # Third call: bump — succeed
        return _make_completed(args, returncode=0, stdout="ok")

    with (
        patch("ai_hats.cli._entry.resolve_project_from_cwd", return_value=_project_value(project)),
        patch("ai_hats.cli.maintenance._get_installed_version", side_effect=["new-version-X"]),
        patch("ai_hats.cli.maintenance._snapshot_library", return_value={}),
        patch("ai_hats.cli.maintenance._snapshot_dep_versions", return_value={}),
        patch("ai_hats.cli.maintenance._snapshot_composition", return_value=(set(), set())),
        patch("ai_hats.cli.maintenance._format_component_diff", return_value=False),
        patch(
            "ai_hats.cli.maintenance._build_update_cmd",
            return_value=["uv", "pip", "install", "ai-hats"],
        ),
        patch("ai_hats.cli.maintenance._get_changelog", return_value=""),
        patch("ai_hats.cli.maintenance._assembler") as mock_asm_factory,
        patch("ai_hats.cli.maintenance._probe_remote_state", return_value=None),
        patch("subprocess.run", side_effect=fake_run),
    ):
        # old_version = "old-v" (module-level __version__ at import time);
        # patch it so the diff is unambiguous.
        with patch("ai_hats.__version__", "old-v"):
            result = CliRunner().invoke(update, [])

    assert result.exit_code == 0, f"update failed: {result.output}"

    # Find the bump subprocess invocation among captured calls
    bump_calls = [
        c
        for c in captured_calls
        if len(c[0]) >= 3 and c[0][1:3] == ("-m", "ai_hats._bump_internal")
    ]
    assert bump_calls, f"expected subprocess bump call, got: {[c[0] for c in captured_calls]}"
    args, kwargs = bump_calls[0]
    assert args[0] == sys.executable, f"wrong interpreter: {args[0]}"
    assert kwargs.get("cwd") == str(project), f"wrong cwd: {kwargs.get('cwd')}"
    assert kwargs.get("check") is False, "must not raise on bump exit code"
    # HATS-469: in-process pipeline (was asm.bump) should NOT be called
    # when version changed — subprocess path takes over.
    assert not mock_asm_factory.return_value._refresh.called, (
        "in-process _refresh fired despite version change"
    )


def test_update_runs_bump_in_process_when_version_unchanged(tmp_path: Path) -> None:
    """When versions match, in-process pipeline runs (no subprocess).

    HATS-469: ``Assembler.bump`` was removed; the in-process pipeline now
    composes ``_run_v07_migration`` + ``compose_for_role`` + ``_refresh``
    + ``_run_diagnostics`` inline in ``cli/maintenance.py``. We spy on
    ``_refresh`` as the canonical "in-process pipeline fired" signal.
    """
    project = _setup_update_test_env(tmp_path)
    bump_result_stub = MagicMock(rules=[], skills=[], errors=[])

    def fake_run(args, **kwargs):
        # pip install + verify should both succeed; no bump subprocess expected
        return _make_completed(args, returncode=0, stdout="ok")

    from ai_hats.config.project import ProjectConfig

    mock_asm = MagicMock()
    mock_asm.project_dir = project
    mock_asm.layout = ProjectLayout.at(project)
    mock_asm.project_config = ProjectConfig(provider="claude", default_role="assistant")
    # mock_asm._refresh returns None (matches real signature); the bump-result
    # equivalent is now ``compose_for_role(...)``, patched separately below.

    with (
        patch("ai_hats.cli._entry.resolve_project_from_cwd", return_value=_project_value(project)),
        patch("ai_hats.cli.maintenance._get_installed_version", side_effect=["same-version"]),
        patch("ai_hats.cli.maintenance._snapshot_library", return_value={}),
        patch("ai_hats.cli.maintenance._snapshot_dep_versions", return_value={}),
        patch("ai_hats.cli.maintenance._snapshot_composition", return_value=(set(), set())),
        patch("ai_hats.cli.maintenance._format_component_diff", return_value=False),
        patch(
            "ai_hats.cli.maintenance._build_update_cmd",
            return_value=["uv", "pip", "install", "ai-hats"],
        ),
        patch("ai_hats.cli.maintenance._get_changelog", return_value=""),
        patch("ai_hats.cli.maintenance._assembler", return_value=mock_asm),
        patch("ai_hats.cli.maintenance._probe_remote_state", return_value=None),
        patch(
            "ai_hats.composition_seam._candidate_plan",
            return_value=(mock_asm, bump_result_stub, ()),
        ),
        patch("subprocess.run", side_effect=fake_run) as mock_run,
        patch("ai_hats.__version__", "same-version"),
    ):
        result = CliRunner().invoke(update, [])

    assert result.exit_code == 0, f"update failed: {result.output}"
    # subprocess called for pip install + verify only — never for bump
    bump_calls = [
        c
        for c in mock_run.call_args_list
        if len(c.args[0]) >= 3 and tuple(c.args[0][1:3]) == ("-m", "ai_hats._bump_internal")
    ]
    assert not bump_calls, f"unexpected bump subprocess: {bump_calls}"
    # in-process pipeline fired exactly once (signal = _refresh call)
    assert mock_asm._refresh.call_count == 1, (
        f"in-process _refresh call count: {mock_asm._refresh.call_count}"
    )


# ---------- HATS-581: config-tolerant self update ----------


def _run_degraded_update(tmp_path, *, version_changed, assembler_side_effect):
    """Invoke ``update`` on the degraded path; return (result, captured_calls)."""
    project = _setup_update_test_env(tmp_path)
    installed = "new-version-X" if version_changed else "same-version"
    old_version = "old-v" if version_changed else "same-version"
    captured: list[tuple] = []

    def fake_run(args, **kwargs):
        captured.append((tuple(args), kwargs))
        return _make_completed(args, returncode=0, stdout="ok")

    with (
        patch("ai_hats.cli._entry.resolve_project_from_cwd", return_value=_project_value(project)),
        patch("ai_hats.cli.maintenance._get_installed_version", side_effect=[installed]),
        patch("ai_hats.cli.maintenance._snapshot_library", return_value={}),
        patch("ai_hats.cli.maintenance._snapshot_dep_versions", return_value={}),
        patch("ai_hats.cli.maintenance._snapshot_composition", return_value=(set(), set())),
        patch("ai_hats.cli.maintenance._format_component_diff", return_value=False),
        patch(
            "ai_hats.cli.maintenance._build_update_cmd",
            return_value=["uv", "pip", "install", "ai-hats"],
        ),
        patch("ai_hats.cli.maintenance._get_changelog", return_value=""),
        patch("ai_hats.cli.maintenance._assembler", side_effect=assembler_side_effect),
        patch("ai_hats.cli.maintenance._probe_remote_state", return_value=None),
        patch("subprocess.run", side_effect=fake_run),
        patch("ai_hats.__version__", old_version),
    ):
        result = CliRunner().invoke(update, [])
    return result, captured


def _bump_subprocess_calls(captured: list[tuple]) -> list[tuple]:
    return [c for c in captured if len(c[0]) >= 3 and c[0][1:3] == ("-m", "ai_hats._bump_internal")]


def test_update_degrades_on_unparseable_config(tmp_path: Path) -> None:
    """HATS-581 Fix #1: a config the INSTALLED code can't parse must not block
    ``self update``. The pre-install read raises ProjectConfigError; update
    degrades, installs, and forces the fresh-interpreter bump to heal it."""
    mock_asm = MagicMock()
    result, captured = _run_degraded_update(
        tmp_path,
        version_changed=True,
        # 1st call (pre-install) raises; 2nd (post-bump re-read) succeeds.
        assembler_side_effect=[ProjectConfigError("unknown key 'x'"), mock_asm],
    )

    assert result.exit_code == 0, f"update crashed: {result.output}"
    assert "not parseable by the installed version" in result.output
    assert _bump_subprocess_calls(captured), (
        f"expected heal bump subprocess, got: {[c[0] for c in captured]}"
    )


def test_update_forces_subprocess_bump_when_config_unreadable(tmp_path: Path) -> None:
    """HATS-581 Fix #1: even when versions match, an unreadable config forces
    the SUBPROCESS bump (in-process would re-run the un-parsing code)."""
    mock_asm = MagicMock()
    result, captured = _run_degraded_update(
        tmp_path,
        version_changed=False,
        assembler_side_effect=[ProjectConfigError("unknown key 'x'"), mock_asm],
    )

    assert result.exit_code == 0, f"update crashed: {result.output}"
    assert _bump_subprocess_calls(captured), (
        "config_unreadable must force the subprocess bump even with no "
        f"version change; calls: {[c[0] for c in captured]}"
    )
    # in-process pipeline must NOT have fired
    assert not mock_asm._refresh.called, "in-process _refresh fired on degraded path"


def test_update_postbump_snapshot_tolerates_unhealed_config(tmp_path: Path) -> None:
    """HATS-581 Fix #1: if the bump can't heal (non-strippable error), the
    post-bump re-read still raises — update must finish cleanly, no traceback."""
    result, captured = _run_degraded_update(
        tmp_path,
        version_changed=True,
        # Both pre-install and post-bump reads raise (config stays broken).
        assembler_side_effect=[
            ProjectConfigError("schema_version: int required"),
            ProjectConfigError("schema_version: int required"),
        ],
    )

    assert result.exit_code == 0, f"update crashed: {result.output}"
    assert "Traceback" not in result.output
    assert _bump_subprocess_calls(captured)


# ---------- HATS-441: refuse silent downgrade ----------


def _entry(
    *,
    ahead: int | None,
    behind: int | None,
    installed_sha: str = "aaaaaaa1111",
    latest_sha: str = "bbbbbbb2222",
    installed_label: str | None = None,
    latest_label: str | None = None,
) -> CacheEntry:
    """Build a ``CacheEntry`` with controlled ahead/behind axes for gate tests."""
    return CacheEntry(
        checked_at=datetime.now(timezone.utc),
        installed_sha=installed_sha,
        latest_sha=latest_sha,
        remote_url="https://github.com/muratovv/ai-hats.git",
        behind=behind,
        ahead=ahead,
        installed_label=installed_label,
        latest_label=latest_label,
    )


def _invoke_update(
    args: list[str],
    *,
    run_check_return,
    tmp_path: Path,
    fail_install: bool = False,
    project: Path | None = None,
    package_version: str = "same-version",
) -> tuple[int, str, list[tuple]]:
    """Invoke ``update`` with all heavy I/O patched; return (exit, output, subprocess calls).

    ``fail_install`` makes the legacy in-place ``pip install`` subprocess return
    a non-zero code, exercising the HATS-718 failure branch (must exit 1).
    """
    project = project or _setup_update_test_env(tmp_path)
    captured: list[tuple] = []

    def fake_run(cmd_args, **kwargs):
        captured.append((tuple(cmd_args), kwargs))
        if fail_install and tuple(cmd_args) == ("uv", "pip", "install", "ai-hats"):
            return _make_completed(cmd_args, returncode=1, stderr="uv boom")
        return _make_completed(cmd_args, returncode=0, stdout="ok")

    with (
        patch("ai_hats.cli._entry.resolve_project_from_cwd", return_value=_project_value(project)),
        patch("ai_hats.cli.maintenance._get_installed_version", side_effect=["same-version"]),
        patch("ai_hats.cli.maintenance._snapshot_library", return_value={}),
        patch("ai_hats.cli.maintenance._snapshot_dep_versions", return_value={}),
        patch("ai_hats.cli.maintenance._snapshot_composition", return_value=(set(), set())),
        patch("ai_hats.cli.maintenance._format_component_diff", return_value=False),
        patch(
            "ai_hats.cli.maintenance._build_update_cmd",
            return_value=["uv", "pip", "install", "ai-hats"],
        ),
        patch("ai_hats.cli.maintenance._get_changelog", return_value=""),
        patch("ai_hats.cli.maintenance._assembler") as mock_asm_factory,
        patch("ai_hats.update_check.checker.run_check", return_value=run_check_return),
        patch("subprocess.run", side_effect=fake_run),
        patch("ai_hats.__version__", package_version),
    ):
        from ai_hats.config.project import ProjectConfig

        mock_asm = mock_asm_factory.return_value
        mock_asm.project_dir = project
        mock_asm.layout = ProjectLayout.at(project)
        mock_asm.project_config = ProjectConfig(provider="claude")
        mock_asm.bump.return_value = MagicMock(
            rules=[],
            skills=[],
            errors=[],
        )
        result = CliRunner().invoke(update, args)
    return result.exit_code, result.output, captured


def _install_called(captured: list[tuple]) -> bool:
    return any(tuple(c[0]) == ("uv", "pip", "install", "ai-hats") for c in captured)


def test_update_refuses_when_installed_ahead(tmp_path: Path) -> None:
    """ahead>0, behind==0 → exit 3, no pip install, refusal message."""
    exit_code, output, captured = _invoke_update(
        [],
        run_check_return=_entry(
            ahead=2, behind=0, installed_label="v0.6.1-77", latest_label="v0.6.1-70"
        ),
        tmp_path=tmp_path,
    )
    assert exit_code == DOWNGRADE_REFUSAL_EXIT_CODE == 3, (
        f"expected exit 3, got {exit_code}; output:\n{output}"
    )
    assert "Refusing to downgrade" in output, f"missing refusal text:\n{output}"
    assert "--force-downgrade" in output, f"missing override hint:\n{output}"
    assert "v0.6.1-77" in output and "v0.6.1-70" in output, (
        f"refusal omits version labels:\n{output}"
    )
    assert not _install_called(captured), f"pip install ran despite refusal: {captured}"


def test_update_refuses_when_diverged(tmp_path: Path) -> None:
    """ahead>0, behind>0 → exit 3, no pip install, 'diverged' wording."""
    exit_code, output, captured = _invoke_update(
        [],
        run_check_return=_entry(ahead=1, behind=3),
        tmp_path=tmp_path,
    )
    assert exit_code == DOWNGRADE_REFUSAL_EXIT_CODE, (
        f"expected exit 3, got {exit_code}; output:\n{output}"
    )
    assert "diverged" in output.lower(), f"missing 'diverged' wording:\n{output}"
    assert "Refusing to downgrade" in output, f"missing refusal text:\n{output}"
    assert not _install_called(captured), f"pip install ran despite refusal: {captured}"


def test_update_force_downgrade_bypasses_gate(tmp_path: Path) -> None:
    """--force-downgrade with ahead state → exit 0, warning printed, pip runs."""
    exit_code, output, captured = _invoke_update(
        ["--force-downgrade"],
        run_check_return=_entry(ahead=2, behind=0),
        tmp_path=tmp_path,
    )
    assert exit_code == 0, f"expected exit 0, got {exit_code}; output:\n{output}"
    assert "--force-downgrade bypasses" in output, f"missing flag warning:\n{output}"
    assert "Refusing to downgrade" not in output, f"refusal printed despite override:\n{output}"
    assert _install_called(captured), f"pip install did not run with --force-downgrade: {captured}"


def test_update_proceeds_when_behind(tmp_path: Path) -> None:
    """behind>0, ahead==0 → normal update path: no refusal, pip runs."""
    exit_code, output, captured = _invoke_update(
        [],
        run_check_return=_entry(ahead=0, behind=4),
        tmp_path=tmp_path,
    )
    assert exit_code == 0, f"expected exit 0, got {exit_code}; output:\n{output}"
    assert "Refusing to downgrade" not in output, f"unexpected refusal:\n{output}"
    assert "--force-downgrade bypasses" not in output, (
        f"unexpected flag warning without --force-downgrade:\n{output}"
    )
    assert _install_called(captured), f"pip install missing: {captured}"


def test_update_proceeds_when_probe_unknown(tmp_path: Path) -> None:
    """run_check returns None (non-git install / probe failure) → proceed."""
    exit_code, output, captured = _invoke_update(
        [],
        run_check_return=None,
        tmp_path=tmp_path,
    )
    assert exit_code == 0, f"expected exit 0, got {exit_code}; output:\n{output}"
    assert "Refusing to downgrade" not in output, f"unexpected refusal on unknown probe:\n{output}"
    assert _install_called(captured), f"pip install missing: {captured}"


def test_update_skips_pip_when_installed_sha_matches_remote(tmp_path: Path) -> None:
    """installed_sha == latest_sha → pip install short-circuited, bump still runs.

    HATS-follow-up: when ``run_check`` confirms the installed SHA matches
    remote ``master``, the unconditional ``pip install --force-reinstall``
    is a 10-15s no-op (~minute on slow links) that users have mistaken
    for a hang. Reuse the probe entry to short-circuit pip; bump still
    runs so any pending in-process migrations apply.
    """
    same_sha = "deadbeefcafe1234"
    exit_code, output, captured = _invoke_update(
        [],
        run_check_return=_entry(
            ahead=0,
            behind=0,
            installed_sha=same_sha,
            latest_sha=same_sha,
        ),
        tmp_path=tmp_path,
    )
    assert exit_code == 0, f"expected exit 0, got {exit_code}; output:\n{output}"
    assert not _install_called(captured), f"pip install ran despite SHA match: {captured}"
    assert "Already up to date" in output, f"missing already-up-to-date banner:\n{output}"
    assert "skipping reinstall" in output, f"missing skip-reinstall dim hint:\n{output}"
    # Verify subprocess must not run when pip was skipped — nothing to verify.
    verify_called = any(
        len(c[0]) >= 4 and c[0][1:4] == ("-m", "ai_hats._bootstrap") for c in captured
    )
    assert not verify_called, f"_bootstrap verify ran despite skipped install: {captured}"


def test_update_proceeds_when_ahead_behind_axes_none(tmp_path: Path) -> None:
    """run_check returns entry with ahead=None or behind=None (no git fetch).

    Defensive: HATS-432 sets these to None when ``git fetch`` into pkg dir
    fails (non-git install, network down). Gate MUST NOT fire — fall back to
    current behaviour.
    """
    exit_code, output, captured = _invoke_update(
        [],
        run_check_return=_entry(ahead=None, behind=None),
        tmp_path=tmp_path,
    )
    assert exit_code == 0, f"expected exit 0, got {exit_code}; output:\n{output}"
    assert "Refusing to downgrade" not in output, (
        f"unexpected refusal on unresolved axes:\n{output}"
    )
    assert _install_called(captured), f"pip install missing: {captured}"


def test_update_legacy_install_failure_exits_1(tmp_path: Path) -> None:
    """HATS-718: legacy in-place ``pip install`` failure → exit 1 (not 0).

    Fail-under-revert: the pre-fix bare ``return`` after the red text leaves
    click's exit code at 0, so the ``exit_code == 1`` assertion fails.
    """
    exit_code, output, captured = _invoke_update(
        [],
        run_check_return=_entry(ahead=0, behind=4),
        tmp_path=tmp_path,
        fail_install=True,
    )
    assert exit_code == 1, f"expected exit 1 on failed install, got {exit_code}; output:\n{output}"
    assert "Update failed" in output, f"missing failure text:\n{output}"


# ---------- HATS-647: managed blue-green versioned install ----------

from ai_hats.cli import maintenance as _mnt  # noqa: E402
from ai_hats.cli.maintenance import (  # noqa: E402
    _build_install_cmd,
    _flip_current,
    _is_managed_install,
    _run_managed_versioned_update,
)
from ai_hats.channel import resolve_channel  # noqa: E402
from ai_hats.models import Channel  # noqa: E402
from ai_hats.version_refs import is_complete, read_current_sha  # noqa: E402


def _edge_res(url: str, sha: str):
    """HATS-764: build the edge ChannelResolution the managed-update tests
    install with — replaces the old (url=, target_sha=) call shape."""
    return resolve_channel(Channel.EDGE, repo=url, head_sha=sha)


def test_is_managed_editable_is_false(tmp_path, monkeypatch):
    """Editable dev checkout never gets versioned."""
    monkeypatch.setattr(_mnt, "_is_editable_install", lambda: (True, "file:///src"))
    assert _is_managed_install(ProjectLayout.at(tmp_path)) is False


def test_active_venv_root_uses_prefix_not_resolved_symlink(tmp_path, monkeypatch):
    """Regression guard (HATS-647): a venv's ``bin/python`` is a symlink to the
    base interpreter, so ``Path(sys.executable).resolve()`` escapes the venv.
    ``_active_venv_root`` must use ``sys.prefix`` instead — this reproduces the
    exact symlink mechanism with a real symlink, no subprocess/pip needed.

    Fail-under-revert: switching back to
    ``Path(sys.executable).resolve().parent.parent`` resolves the symlink to
    ``<base>/bin/python`` → ``<base>`` ≠ the venv root, so the assert fails.
    """
    venv = tmp_path / "venv"
    (venv / "bin").mkdir(parents=True)
    base_python = tmp_path / "base" / "bin" / "python3"
    base_python.parent.mkdir(parents=True)
    base_python.write_text("#!/bin/sh\n")  # stand-in base interpreter
    venv_python = venv / "bin" / "python"
    venv_python.symlink_to(base_python)  # exactly what `python -m venv` does
    monkeypatch.setattr(_mnt.sys, "prefix", str(venv))
    monkeypatch.setattr(_mnt.sys, "executable", str(venv_python))
    # Correct (sys.prefix) → the venv. Regressed (resolve executable) → base.
    assert _mnt._active_venv_root() == venv
    assert _mnt._active_venv_root() != base_python.parent.parent


def test_is_managed_default_venv(tmp_path, monkeypatch):
    """Active venv (sys.prefix) == <ai_hats_dir>/.venv → managed."""
    monkeypatch.delenv(ENV_AI_HATS_DIR, raising=False)
    monkeypatch.setattr(_mnt, "_is_editable_install", lambda: (False, None))
    venv = tmp_path / ".agent" / "ai-hats" / ".venv"
    monkeypatch.setattr(_mnt.sys, "prefix", str(venv))
    assert _is_managed_install(ProjectLayout.at(tmp_path)) is True


def test_is_managed_versioned_venv(tmp_path, monkeypatch):
    """Active venv (sys.prefix) under versions/<sha>/ → managed."""
    monkeypatch.delenv(ENV_AI_HATS_DIR, raising=False)
    monkeypatch.setattr(_mnt, "_is_editable_install", lambda: (False, None))
    venv = tmp_path / ".agent" / "ai-hats" / "versions" / "deadbeef"
    monkeypatch.setattr(_mnt.sys, "prefix", str(venv))
    assert _is_managed_install(ProjectLayout.at(tmp_path)) is True


def test_is_managed_override_venv_is_false(tmp_path, monkeypatch):
    """Active venv (sys.prefix) is a user-owned path elsewhere → not managed."""
    monkeypatch.delenv(ENV_AI_HATS_DIR, raising=False)
    monkeypatch.setattr(_mnt, "_is_editable_install", lambda: (False, None))
    venv = tmp_path / "user-owned"
    monkeypatch.setattr(_mnt.sys, "prefix", str(venv))
    assert _is_managed_install(ProjectLayout.at(tmp_path)) is False


# HATS-1617 replaced the HATS-655 dormant-versioned-layout advisory with a
# contract-skew check; its unit coverage lives in tests/test_launcher_contract.py.


def test_installed_launcher_path_resolution(tmp_path, monkeypatch):
    import shutil

    # 1. AI_HATS_LAUNCHER_DEST wins.
    monkeypatch.setenv(ENV_LAUNCHER_DEST, str(tmp_path / "custom" / "ai-hats"))
    assert _mnt._installed_launcher_path() == tmp_path / "custom" / "ai-hats"
    # 2. unset + on PATH → which().
    monkeypatch.delenv(ENV_LAUNCHER_DEST, raising=False)
    monkeypatch.setattr(shutil, "which", lambda _: "/opt/bin/ai-hats")
    assert _mnt._installed_launcher_path() == Path("/opt/bin/ai-hats")
    # 3. unset + not on PATH → documented default.
    monkeypatch.setattr(shutil, "which", lambda _: None)
    assert _mnt._installed_launcher_path() == Path.home() / ".local" / "bin" / "ai-hats"


def test_build_install_cmd_passes_spec_through():
    """HATS-764: thin uv wrapper — the pre-shaped install_spec is passed verbatim."""
    url_cmd = _build_install_cmd("/v/bin/python", "ai-hats @ git+ssh://x/ai-hats.git@abc")
    assert url_cmd[:3] == ["uv", "pip", "install"]  # HATS-763: uv engine
    assert url_cmd[url_cmd.index("--python") + 1] == "/v/bin/python"  # B1
    assert "--reinstall" in url_cmd
    assert url_cmd[-1] == "ai-hats @ git+ssh://x/ai-hats.git@abc"
    local_cmd = _build_install_cmd("/v/bin/python", "/local/path")
    assert local_cmd[-1] == "/local/path"


def test_flip_current_atomic_write(tmp_path, monkeypatch):
    """_flip_current writes the sha to versions/current and is overwrite-safe."""
    monkeypatch.delenv(ENV_AI_HATS_DIR, raising=False)
    _flip_current(ProjectLayout.at(tmp_path).versions, "aaaa1111")
    assert ProjectLayout.at(tmp_path).versions.current_pointer.read_text().strip() == "aaaa1111"
    _flip_current(ProjectLayout.at(tmp_path).versions, "bbbb2222")  # idempotent overwrite
    assert ProjectLayout.at(tmp_path).versions.current_pointer.read_text().strip() == "bbbb2222"


def _versioned_fake_run(*, fail_at=None, bump_rec=None):
    """subprocess.run side-effect for _run_managed_versioned_update.

    Creates the venv dir on `uv venv`, succeeds for each phase unless
    `fail_at` ('venv'|'install'|'verify') matches; records bump python.
    """

    def fake_run(args, **kwargs):
        a = list(args)
        if "venv" in a and "uv" in a:  # uv venv --python <ver> <target>
            if fail_at == "venv":
                return _make_completed(a, returncode=1, stderr="venv boom")
            target = Path(a[-1])
            (target / "bin").mkdir(parents=True, exist_ok=True)
            # `uv venv` lays down the interpreter. HATS-790: there is no
            # bin/ai-hats console script anymore — the venv is "usable"
            # (read_current_sha-acceptable) once bin/python exists alongside the
            # .complete sentinel (HATS-657: interpreter present; HATS-648:
            # sentinel written last by self update).
            (target / "bin" / "python").write_text("#!/bin/sh\n")
            return _make_completed(a, returncode=0)
        if "pip" in a:
            return _make_completed(
                a, returncode=1 if fail_at == "install" else 0, stderr="pip boom"
            )
        if any("_bootstrap" in x for x in a):
            return _make_completed(
                a, returncode=1 if fail_at == "verify" else 0, stderr="verify boom"
            )
        if "-c" in a:  # _version_string
            return _make_completed(a, returncode=0, stdout="9.9.9\n")
        if any("_bump_internal" in x for x in a):
            if bump_rec is not None:
                bump_rec.append(a[0])
            return _make_completed(a, returncode=0)
        return _make_completed(a, returncode=0)

    return fake_run


def test_managed_update_happy_path_flips_current(tmp_path, monkeypatch):
    """Full managed update: installs into versions/<sha>, flips current, bumps
    with the NEW venv python."""
    monkeypatch.delenv(ENV_AI_HATS_DIR, raising=False)
    monkeypatch.setattr(_mnt, "_get_changelog", lambda: "")
    bump_rec: list[str] = []
    with patch("subprocess.run", side_effect=_versioned_fake_run(bump_rec=bump_rec)):
        _run_managed_versioned_update(
            ProjectLayout.at(tmp_path),
            _edge_res("git+ssh://x/ai-hats.git", "cafef00d"),
            old_version="1.0.0",
            active_role="assistant",
            config_unreadable=False,
            migrate_force=False,
            check_branches=False,
            live_prefix=tmp_path / "elsewhere",
        )
    assert read_current_sha(ProjectLayout.at(tmp_path).versions) == "cafef00d"
    # HATS-648: the .complete sentinel is written on a fully-successful install.
    assert is_complete(ProjectLayout.at(tmp_path).versions, "cafef00d")
    # Bump ran with the NEW venv's python, not sys.executable.
    expected_python = str(ProjectLayout.at(tmp_path).versions.dir("cafef00d") / "bin" / "python")
    assert bump_rec == [expected_python]


def test_managed_update_venv_create_failure_exits_1(tmp_path, monkeypatch):
    """HATS-718: ``python -m venv`` failure → exit 1 (not a bare return/exit 0),
    and current is NOT flipped."""
    monkeypatch.delenv(ENV_AI_HATS_DIR, raising=False)
    with patch("subprocess.run", side_effect=_versioned_fake_run(fail_at="venv")):
        with pytest.raises(SystemExit) as exc:
            _run_managed_versioned_update(
                ProjectLayout.at(tmp_path),
                _edge_res("git+ssh://x/ai-hats.git", "cafef00d"),
                old_version="1.0.0",
                active_role=None,
                config_unreadable=False,
                migrate_force=False,
                check_branches=False,
                live_prefix=tmp_path / "elsewhere",
            )
    assert exc.value.code == 1, f"expected exit 1, got {exc.value.code!r}"
    assert read_current_sha(ProjectLayout.at(tmp_path).versions) is None  # never flipped


def test_managed_update_install_failure_does_not_flip(tmp_path, monkeypatch):
    """pip install fails → exit 1 (HATS-718), current is NOT flipped (tool stays
    on old sha) and no bump runs."""
    monkeypatch.delenv(ENV_AI_HATS_DIR, raising=False)
    bump_rec: list[str] = []
    with patch(
        "subprocess.run", side_effect=_versioned_fake_run(fail_at="install", bump_rec=bump_rec)
    ):
        with pytest.raises(SystemExit) as exc:
            _run_managed_versioned_update(
                ProjectLayout.at(tmp_path),
                _edge_res("git+ssh://x/ai-hats.git", "cafef00d"),
                old_version="1.0.0",
                active_role="assistant",
                config_unreadable=False,
                migrate_force=False,
                check_branches=False,
                live_prefix=tmp_path / "elsewhere",
            )
    assert exc.value.code == 1, f"expected exit 1, got {exc.value.code!r}"
    assert read_current_sha(ProjectLayout.at(tmp_path).versions) is None  # never flipped
    assert not ProjectLayout.at(tmp_path).versions.current_pointer.exists()
    assert bump_rec == []  # bump skipped on failed install


def test_managed_update_verify_failure_does_not_flip(tmp_path, monkeypatch):
    """Post-install verify fails → exit 1 (HATS-718), current is NOT flipped, and
    the residual dir carries NO .complete sentinel (HATS-648) so the recovery
    sweep reclaims it and read_current_sha never trusts it."""
    monkeypatch.delenv(ENV_AI_HATS_DIR, raising=False)
    with patch("subprocess.run", side_effect=_versioned_fake_run(fail_at="verify")):
        with pytest.raises(SystemExit) as exc:
            _run_managed_versioned_update(
                ProjectLayout.at(tmp_path),
                _edge_res("git+ssh://x/ai-hats.git", "cafef00d"),
                old_version="1.0.0",
                active_role=None,
                config_unreadable=False,
                migrate_force=False,
                check_branches=False,
                live_prefix=tmp_path / "elsewhere",
            )
    assert exc.value.code == 1, f"expected exit 1, got {exc.value.code!r}"
    assert read_current_sha(ProjectLayout.at(tmp_path).versions) is None
    # The half-written dir exists but is incomplete — no sentinel.
    assert ProjectLayout.at(tmp_path).versions.dir("cafef00d").is_dir()
    assert not is_complete(ProjectLayout.at(tmp_path).versions, "cafef00d")


def _launcher_recreated_live_venv(tmp_path: Path) -> Path:
    """versions/<sha> as the launcher's heal leaves it: bin/python present, no
    .complete sentinel, current pointing at it — and it is the venv we run in."""
    layout = ProjectLayout.at(tmp_path)
    vdir = layout.versions.dir("cafef00d")
    (vdir / "bin").mkdir(parents=True)
    (vdir / "bin" / "python").write_text("#!/bin/sh\n")
    _flip_current(layout.versions, "cafef00d")
    assert read_current_sha(layout.versions) is None  # incomplete → not current, by design
    return vdir


def test_managed_update_adopts_the_live_venv_the_launcher_recreated(tmp_path, monkeypatch):
    """Review F5: the launcher recreates versions/<sha> without the sentinel; the
    python side then saw an incomplete target and rmtree'd sys.prefix mid-run.
    The venv this process runs in is verified and adopted, never rebuilt."""
    monkeypatch.delenv(ENV_AI_HATS_DIR, raising=False)
    vdir = _launcher_recreated_live_venv(tmp_path)
    calls: list[list[str]] = []

    def rec_run(args, **kwargs):
        calls.append(list(args))
        return _make_completed(list(args), returncode=0, stdout="9.9.9\n")

    with patch("subprocess.run", side_effect=rec_run):
        _run_managed_versioned_update(
            ProjectLayout.at(tmp_path),
            _edge_res("git+ssh://x/ai-hats.git", "cafef00d"),
            old_version="1.0.0",
            active_role="assistant",
            config_unreadable=False,
            migrate_force=False,
            check_branches=False,
            live_prefix=vdir,
        )

    assert (vdir / "bin" / "python").exists(), "the live venv was rebuilt under us"
    assert not any("venv" in c and "uv" in c for c in calls)
    assert not any("pip" in c for c in calls)
    assert any(c[:3] == [sys.executable, "-m", "ai_hats._bootstrap"] for c in calls), calls
    assert is_complete(ProjectLayout.at(tmp_path).versions, "cafef00d")
    assert read_current_sha(ProjectLayout.at(tmp_path).versions) == "cafef00d"


def test_managed_update_does_not_adopt_a_live_venv_that_fails_verify(tmp_path, monkeypatch):
    monkeypatch.delenv(ENV_AI_HATS_DIR, raising=False)
    vdir = _launcher_recreated_live_venv(tmp_path)

    def rec_run(args, **kwargs):
        a = list(args)
        if any("_bootstrap" in x for x in a):
            return _make_completed(a, returncode=1, stderr="entry point broken")
        return _make_completed(a, returncode=0)

    with patch("subprocess.run", side_effect=rec_run), pytest.raises(SystemExit) as exc:
        _run_managed_versioned_update(
            ProjectLayout.at(tmp_path),
            _edge_res("git+ssh://x/ai-hats.git", "cafef00d"),
            old_version="1.0.0",
            active_role=None,
            config_unreadable=False,
            migrate_force=False,
            check_branches=False,
            live_prefix=vdir,
        )

    assert exc.value.code == 1
    assert (vdir / "bin" / "python").exists(), "a failed verify must not rmtree the live venv"
    assert not is_complete(ProjectLayout.at(tmp_path).versions, "cafef00d")


def test_managed_update_already_current_skips_install(tmp_path, monkeypatch):
    """current already == target + dir present → no venv/pip/verify, bump only."""
    monkeypatch.delenv(ENV_AI_HATS_DIR, raising=False)
    # Pre-seed: a USABLE versions/cafef00d/ venv (bin/python + .complete
    # sentinel) and current → it. HATS-648: completeness requires the sentinel;
    # HATS-657: read_current_sha additionally requires bin/python. HATS-790
    # removed the bin/ai-hats console script, so it is no longer seeded.
    vbin = ProjectLayout.at(tmp_path).versions.dir("cafef00d") / "bin"
    vbin.mkdir(parents=True, exist_ok=True)
    (vbin / "python").write_text("#!/bin/sh\n")
    ProjectLayout.at(tmp_path).versions.sentinel("cafef00d").write_text("", encoding="utf-8")
    _flip_current(ProjectLayout.at(tmp_path).versions, "cafef00d")
    calls: list[list[str]] = []

    def rec_run(args, **kwargs):
        calls.append(list(args))
        return _make_completed(list(args), returncode=0)

    with patch("subprocess.run", side_effect=rec_run):
        _run_managed_versioned_update(
            ProjectLayout.at(tmp_path),
            _edge_res("git+ssh://x/ai-hats.git", "cafef00d"),
            old_version="1.0.0",
            active_role="assistant",
            config_unreadable=False,
            migrate_force=False,
            check_branches=False,
            live_prefix=tmp_path / "elsewhere",
        )
    # No venv create / pip install / verify happened.
    assert not any("venv" in c and "uv" in c for c in calls)
    assert not any("pip" in c for c in calls)
    # Bump ran with sys.executable (the live venv already IS the target).
    assert any(any("_bump_internal" in x for x in c) and c[0] == sys.executable for c in calls)


def test_managed_update_rebuilds_broken_python_versioned(tmp_path, monkeypatch):
    """HATS-657: current → a COMPLETE versioned venv whose bin/python is gone (a
    host python upgrade dangled the interpreter), and this update runs from the
    healed legacy .venv.

    The broken dir must be REBUILT, not reused: read_current_sha returns None
    (not usable) → already_current False, and the reuse gate also requires
    bin/python → the dir falls through to the rmtree+rebuild branch instead of
    being reused with a dead interpreter (which would crash _version_string)."""
    monkeypatch.delenv(ENV_AI_HATS_DIR, raising=False)
    monkeypatch.setattr(_mnt, "_get_changelog", lambda: "")
    monkeypatch.setattr(_mnt, "_is_editable_install", lambda: (False, None))
    # This run came from the (healed) legacy .venv — the post-HATS-656 reality.
    monkeypatch.setattr(sys, "prefix", str(tmp_path / ".agent" / "ai-hats" / ".venv"))
    # Pre-seed a COMPLETE versioned venv (sentinel) but NO bin/python — the
    # host-python-upgrade symptom — and point current at it. HATS-790: bin/python
    # is the sole runnable marker now (no bin/ai-hats console script), so a
    # sentinel-only dir is precisely the complete-but-unrunnable case.
    vbin = ProjectLayout.at(tmp_path).versions.dir("cafef00d") / "bin"
    vbin.mkdir(parents=True, exist_ok=True)
    ProjectLayout.at(tmp_path).versions.sentinel("cafef00d").write_text("", encoding="utf-8")
    _flip_current(ProjectLayout.at(tmp_path).versions, "cafef00d")
    assert (
        read_current_sha(ProjectLayout.at(tmp_path).versions) is None
    )  # broken venv is not usable
    _capture_prints(monkeypatch)

    # Record every subprocess call while delegating to the real fake (which
    # rebuilds bin/python on `uv venv` — HATS-790: no bin/ai-hats console script).
    fake = _versioned_fake_run()
    calls: list[list[str]] = []

    def rec_run(args, **kwargs):
        calls.append(list(args))
        return fake(args, **kwargs)

    with patch("subprocess.run", side_effect=rec_run):
        _run_managed_versioned_update(
            ProjectLayout.at(tmp_path),
            _edge_res("git+ssh://x/ai-hats.git", "cafef00d"),
            old_version="1.0.0",
            active_role=None,
            config_unreadable=False,
            migrate_force=False,
            check_branches=False,
            live_prefix=tmp_path / "elsewhere",
        )
    # REBUILT (not reused): a venv create + pip install ran for the target sha.
    assert any("venv" in c and "uv" in c for c in calls)
    assert any("pip" in c for c in calls)
    # The interpreter is restored and the sha is usable / current again.
    assert (ProjectLayout.at(tmp_path).versions.dir("cafef00d") / "bin" / "python").exists()
    assert read_current_sha(ProjectLayout.at(tmp_path).versions) == "cafef00d"


def test_managed_update_sweeps_incomplete_residue_before_build(tmp_path, monkeypatch):
    """HATS-648: a `self update` reclaims old incomplete residue from a prior
    crashed update (eager sweep at self-update start) while installing the new
    sha."""
    import os
    import time

    monkeypatch.delenv(ENV_AI_HATS_DIR, raising=False)
    monkeypatch.setenv("AI_HATS_TRASH_DIR", str(tmp_path / "trash"))
    monkeypatch.setattr(_mnt, "_get_changelog", lambda: "")
    # Plant aged incomplete residue (no .complete sentinel) from a past crash.
    residue = ProjectLayout.at(tmp_path).versions.dir("0ld0bad0")
    (residue / "bin").mkdir(parents=True, exist_ok=True)
    (residue / "bin" / "ai-hats").write_text("#!/bin/sh\n", encoding="utf-8")
    old = time.time() - 48 * 3600
    os.utime(residue, (old, old))

    with patch("subprocess.run", side_effect=_versioned_fake_run()):
        _run_managed_versioned_update(
            ProjectLayout.at(tmp_path),
            _edge_res("git+ssh://x/ai-hats.git", "cafef00d"),
            old_version="1.0.0",
            active_role=None,
            config_unreadable=False,
            migrate_force=False,
            check_branches=False,
            live_prefix=tmp_path / "elsewhere",
        )
    assert not residue.exists()  # crash residue reclaimed
    assert (
        read_current_sha(ProjectLayout.at(tmp_path).versions) == "cafef00d"
    )  # new install is current


def test_managed_update_reuses_complete_dir_without_reinstall(tmp_path, monkeypatch):
    """HATS-648 safety guard: a COMPLETE versions/<sha>/ that is NOT current is
    reused (current re-flips to it) WITHOUT rmtree+reinstall — a blind reinstall
    would destroy a dir that may be a live pinned run's frozen env."""
    monkeypatch.delenv(ENV_AI_HATS_DIR, raising=False)
    monkeypatch.setattr(_mnt, "_get_changelog", lambda: "")
    # Pre-seed a complete versions/cafef00d/ (sentinel) but point current ELSEWHERE.
    vbin = ProjectLayout.at(tmp_path).versions.dir("cafef00d") / "bin"
    vbin.mkdir(parents=True, exist_ok=True)
    (vbin / "ai-hats").write_text("#!/bin/sh\n")
    (vbin / "python").write_text("#!/bin/sh\n")
    ProjectLayout.at(tmp_path).versions.sentinel("cafef00d").write_text("", encoding="utf-8")
    _flip_current(
        ProjectLayout.at(tmp_path).versions, "0ldc0de0"
    )  # current points at a different sha
    calls: list[list[str]] = []

    def rec_run(args, **kwargs):
        calls.append(list(args))
        return _make_completed(list(args), returncode=0, stdout="9.9.9\n")

    with patch("subprocess.run", side_effect=rec_run):
        _run_managed_versioned_update(
            ProjectLayout.at(tmp_path),
            _edge_res("git+ssh://x/ai-hats.git", "cafef00d"),
            old_version="1.0.0",
            active_role=None,
            config_unreadable=False,
            migrate_force=False,
            check_branches=False,
            live_prefix=tmp_path / "elsewhere",
        )
    # Reused: no rebuild, but current re-flipped to the complete dir.
    assert not any("venv" in c and "uv" in c for c in calls)
    assert not any("pip" in c for c in calls)
    assert read_current_sha(ProjectLayout.at(tmp_path).versions) == "cafef00d"
    assert is_complete(ProjectLayout.at(tmp_path).versions, "cafef00d")


def test_managed_update_reclaims_legacy_venv_when_on_versioned(tmp_path, monkeypatch):
    """HATS-653: an updater already running from a versioned venv (current_run_sha
    not None) reclaims the orphaned legacy .venv during the update."""
    monkeypatch.delenv(ENV_AI_HATS_DIR, raising=False)
    monkeypatch.setenv("AI_HATS_TRASH_DIR", str(tmp_path / "trash"))
    monkeypatch.setattr(_mnt, "_get_changelog", lambda: "")
    # This updater runs FROM versions/0ldc0de0 → current_run_sha resolves.
    monkeypatch.setattr(sys, "prefix", str(ProjectLayout.at(tmp_path).versions.dir("0ldc0de0")))
    legacy = tmp_path / ".agent" / "ai-hats" / ".venv"
    (legacy / "bin").mkdir(parents=True, exist_ok=True)

    with patch("subprocess.run", side_effect=_versioned_fake_run()):
        _run_managed_versioned_update(
            ProjectLayout.at(tmp_path),
            _edge_res("git+ssh://x/ai-hats.git", "cafef00d"),
            old_version="1.0.0",
            active_role=None,
            config_unreadable=False,
            migrate_force=False,
            check_branches=False,
            live_prefix=tmp_path / "elsewhere",
        )
    assert not legacy.exists()  # legacy .venv reclaimed
    assert read_current_sha(ProjectLayout.at(tmp_path).versions) == "cafef00d"


def test_managed_update_keeps_legacy_venv_when_on_venv(tmp_path, monkeypatch):
    """HATS-653: the first migration update runs FROM .venv (current_run_sha None)
    → the legacy .venv is kept (never deleted out from under the live process)."""
    monkeypatch.delenv(ENV_AI_HATS_DIR, raising=False)
    monkeypatch.setenv("AI_HATS_TRASH_DIR", str(tmp_path / "trash"))
    monkeypatch.setattr(_mnt, "_get_changelog", lambda: "")
    legacy = tmp_path / ".agent" / "ai-hats" / ".venv"
    (legacy / "bin").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(sys, "prefix", str(legacy))  # running from .venv itself

    with patch("subprocess.run", side_effect=_versioned_fake_run()):
        _run_managed_versioned_update(
            ProjectLayout.at(tmp_path),
            _edge_res("git+ssh://x/ai-hats.git", "cafef00d"),
            old_version="1.0.0",
            active_role=None,
            config_unreadable=False,
            migrate_force=False,
            check_branches=False,
            live_prefix=tmp_path / "elsewhere",
        )
    assert legacy.exists()  # kept — we ran from it
    assert read_current_sha(ProjectLayout.at(tmp_path).versions) == "cafef00d"


def _capture_prints(monkeypatch):
    printed: list[str] = []
    monkeypatch.setattr(
        _mnt.console,
        "print",
        lambda *a, **k: printed.append(" ".join(str(x) for x in a)),
    )
    return printed


def _update_with_launcher(tmp_path, monkeypatch, stamp):
    """Run a managed update against an installed launcher carrying ``stamp``."""
    monkeypatch.delenv(ENV_AI_HATS_DIR, raising=False)
    monkeypatch.setattr(_mnt, "_get_changelog", lambda: "")
    monkeypatch.setattr(_mnt, "_is_editable_install", lambda: (False, None))
    monkeypatch.setattr(sys, "prefix", str(tmp_path / ".agent" / "ai-hats" / ".venv"))
    launcher = tmp_path / "host-ai-hats"
    launcher.write_text(
        "#!/usr/bin/env bash\n" if stamp is None else f"LAUNCHER_CONTRACT={stamp}\n"
    )
    monkeypatch.setenv(ENV_LAUNCHER_DEST, str(launcher))
    printed = _capture_prints(monkeypatch)

    with patch("subprocess.run", side_effect=_versioned_fake_run()):
        _run_managed_versioned_update(
            ProjectLayout.at(tmp_path),
            _edge_res("git+ssh://x/ai-hats.git", "cafef00d"),
            old_version="1.0.0",
            active_role=None,
            config_unreadable=False,
            migrate_force=False,
            check_branches=False,
            live_prefix=tmp_path / "elsewhere",
        )
    return printed


def test_managed_update_warns_when_launcher_is_behind(tmp_path, monkeypatch):
    """HATS-1617: the success-path contour — the update ran fine, but the host
    launcher resolves by rules this package has moved past."""
    printed = _update_with_launcher(tmp_path, monkeypatch, stamp=None)  # unstamped ⇒ 0

    assert any("host launcher is behind this install" in p for p in printed)
    assert any(str(LAUNCHER_CONTRACT) in p for p in printed)
    assert any("install-launcher.sh" in p for p in printed)


def test_managed_update_silent_when_launcher_is_level(tmp_path, monkeypatch):
    printed = _update_with_launcher(tmp_path, monkeypatch, stamp=LAUNCHER_CONTRACT)

    assert read_current_sha(ProjectLayout.at(tmp_path).versions) == "cafef00d"  # update succeeded
    assert not any("host launcher is behind" in p for p in printed)


def test_managed_update_silent_when_launcher_is_ahead(tmp_path, monkeypatch):
    """One host launcher serves N projects — newer than this one is not skew."""
    printed = _update_with_launcher(tmp_path, monkeypatch, stamp=LAUNCHER_CONTRACT + 5)

    assert not any("host launcher is behind" in p for p in printed)


# ---------- HATS-764: channel routing + per-channel guard ----------

from ai_hats.cli.maintenance import (  # noqa: E402
    _build_managed_resolution,
    _classify_semver_downgrade,
)
from ai_hats.constants import ENV_LAUNCHER_DEST, LAUNCHER_CONTRACT  # noqa: E402
from ai_hats.paths import ENV_AI_HATS_DIR  # noqa: E402


def _setup_channel_env(tmp_path: Path, channel: str, *, extra: str = "") -> Path:
    """A project on ``channel``. With ``path: .`` in ``extra`` the root is the
    local source, so it is made installable (the ai-hats checkout's own shape)."""
    project = tmp_path / "proj"
    project.mkdir()
    if channel == "local" and "path: ." in extra:
        (project / "pyproject.toml").write_text('[project]\nname = "ai-hats"\n')
    (project / PROJECT_CONFIG).write_text(
        "schema_version: 4\n"
        "provider: claude\n"
        "ai_hats_dir: .agent/ai-hats\n"
        "active_role: assistant\ndefault_role: assistant\n"
        f"harness:\n  channel: {channel}\n{extra}"
    )
    return project


def test_semver_downgrade_classify():
    # refuse lower, allow equal/higher, dev-vs-release boundary, unparseable→allow.
    assert _classify_semver_downgrade("0.9.0", "0.8.1") is True
    assert _classify_semver_downgrade("0.8.1", "0.8.1") is False
    assert _classify_semver_downgrade("0.8.0", "0.8.1") is False
    # installed dev precedes the release → upgrading to the release is allowed.
    assert _classify_semver_downgrade("0.8.1.dev105+g589f167", "0.8.1") is False
    # release installed, an older dev target → downgrade.
    assert _classify_semver_downgrade("0.8.1", "0.8.1.dev3") is True
    # unparseable installed (editable 'unknown') → allow.
    assert _classify_semver_downgrade("unknown", "0.8.1") is False


def test_build_managed_resolution_stable():
    r = _build_managed_resolution(
        Channel.STABLE,
        revision_repo=None,
        revision_sha=None,
        harness_repo=None,
        latest_stable="0.8.1",
    )
    assert r.version_id == "0.8.1"
    assert r.install_spec == "ai-hats==0.8.1"
    assert r.mutable is False


def test_build_managed_resolution_revision_pin_wins_over_channel():
    r = _build_managed_resolution(
        Channel.STABLE,
        revision_repo="git+ssh://x/y.git",
        revision_sha="abc123",
        harness_repo=None,
        latest_stable="0.8.1",
    )
    assert r.version_id == "abc123"
    assert r.install_spec == "ai-hats @ git+ssh://x/y.git@abc123"


def test_build_managed_resolution_edge_fetches_repo_head(monkeypatch):
    monkeypatch.delenv(ENV_REPO_URL, raising=False)
    # version_id comes from the edge repo's actual HEAD (ls-remote), not the
    # upstream-master probe (which is hardwired to a possibly-different repo).
    monkeypatch.setattr("ai_hats.channel.fetch_edge_head_sha", lambda repo: "feed1234")
    r = _build_managed_resolution(
        Channel.EDGE,
        revision_repo=None,
        revision_sha=None,
        harness_repo=None,
        latest_stable=None,
    )
    assert r.version_id == "feed1234"
    assert r.install_spec == ("ai-hats @ git+https://github.com/muratovv/ai-hats.git@feed1234")


def test_build_managed_resolution_edge_offline_exits_2(monkeypatch):
    monkeypatch.delenv(ENV_REPO_URL, raising=False)
    monkeypatch.setattr("ai_hats.channel.fetch_edge_head_sha", lambda repo: None)
    with pytest.raises(SystemExit) as exc:
        _build_managed_resolution(
            Channel.EDGE,
            revision_repo=None,
            revision_sha=None,
            harness_repo=None,
            latest_stable=None,
        )
    assert exc.value.code == 2


def test_update_stable_refuses_semver_downgrade(tmp_path, monkeypatch):
    """channel: stable + a lower published tag than installed → exit 3."""
    project = _setup_channel_env(tmp_path, "stable")
    monkeypatch.setattr("ai_hats.channel.fetch_latest_stable_version", lambda: "0.0.1")
    exit_code, output, _ = _invoke_update(
        [],
        run_check_return=None,
        tmp_path=tmp_path,
        project=project,
        package_version="0.9.0",
    )
    assert exit_code == DOWNGRADE_REFUSAL_EXIT_CODE == 3, output
    assert "newer than" in output and "0.0.1" in output


def test_update_stable_fetch_unreachable_exits_2(tmp_path, monkeypatch):
    """channel: stable + PyPI unreachable → fail loud, exit 2, no silent fallback."""
    from ai_hats.channel import ChannelResolveError

    project = _setup_channel_env(tmp_path, "stable")

    def boom():
        raise ChannelResolveError("could not resolve latest stable version from PyPI")

    monkeypatch.setattr("ai_hats.channel.fetch_latest_stable_version", boom)
    exit_code, output, _ = _invoke_update(
        [],
        run_check_return=None,
        tmp_path=tmp_path,
        project=project,
        package_version="0.9.0",
    )
    assert exit_code == 2, output
    assert "could not resolve latest stable version from PyPI" in output


@pytest.mark.parametrize(
    ("verify_returncode", "expected_exit"),
    [(0, 0), (1, 1)],
    ids=["verified", "verify-failed"],
)
def test_update_local_editable_in_place(tmp_path, monkeypatch, verify_returncode, expected_exit):
    """channel: local → `uv pip install -e <path>` in place, no versioned dir;
    a relative ``path`` resolves against the project root, never the cwd."""
    project = _setup_channel_env(tmp_path, "local", extra="  path: .\n")
    captured: list[list[str]] = []

    def fake_run(args, **kwargs):
        captured.append(list(args))
        if list(args)[1:4] == ["-m", "ai_hats._bootstrap", "verify"]:
            return _make_completed(
                list(args),
                returncode=verify_returncode,
                stderr="ai_hats.steps entry point is broken",
            )
        return _make_completed(list(args), returncode=0)

    monkeypatch.setattr("shutil.which", lambda _n: "/usr/bin/uv")  # _require_uv passes
    with (
        patch("ai_hats.cli._entry.resolve_project_from_cwd", return_value=_project_value(project)),
        patch("subprocess.run", side_effect=fake_run),
    ):
        result = CliRunner().invoke(update, [])
    assert result.exit_code == expected_exit, result.output
    if verify_returncode:
        assert "Post-install verify failed" in result.output
        assert "ai_hats.steps entry point is broken" in result.output
        return
    editable = [c for c in captured if c[:3] == ["uv", "pip", "install"] and c[-2] == "-e"]
    assert len(editable) == 1, f"expected one editable install, got {captured}"
    assert editable[0][-1] == str(project)
    # No versioned dir is created for a local editable install.
    assert not (project / ".agent" / "ai-hats" / "versions").exists()


def test_update_invalidates_update_cache(tmp_path, monkeypatch):
    """HATS-781: a successful `self update` drops the stale update-check cache
    so the banner stops nagging with the pre-update delta."""
    project = _setup_channel_env(tmp_path, "local", extra="  path: .\n")
    cache_file = _seed_update_cache(project)
    assert cache_file.exists()

    def fake_run(args, **kwargs):
        return _make_completed(list(args), returncode=0)

    monkeypatch.setattr("shutil.which", lambda _n: "/usr/bin/uv")
    with (
        patch("ai_hats.cli._entry.resolve_project_from_cwd", return_value=_project_value(project)),
        patch("subprocess.run", side_effect=fake_run),
    ):
        result = CliRunner().invoke(update, [])
    assert result.exit_code == 0, result.output
    assert not cache_file.exists()


def _local_no_source(tmp_path: Path, monkeypatch) -> Path:
    """`channel: local`, no `path`, a project root that is not a Python project,
    and no editable install to detect — the shape a git-installed host leaves.
    The test process IS an editable install, so the dist-metadata read is the
    one boundary replaced here (test-isolation exit 3, recorded)."""
    project = _setup_channel_env(tmp_path, "local")
    _seed_healthy_layers(project)
    monkeypatch.delenv(ENV_AI_HATS_INIT_SRC, raising=False)
    monkeypatch.setattr("ai_hats.cli.maintenance._is_editable_install", lambda: (False, None))
    return project


def test_update_local_without_source_installs_edge_and_names_the_fix(tmp_path, monkeypatch):
    """A local channel whose source cannot install is healed for this run — edge
    lands, the yaml stays, and the output names the one command that fixes it."""
    project = _local_no_source(tmp_path, monkeypatch)
    before = (project / PROJECT_CONFIG).read_text()

    exit_code, output, captured = _invoke_update(
        [], run_check_return=None, tmp_path=tmp_path, project=project
    )

    assert exit_code == 0, output
    assert _install_called(captured), captured
    assert not any("-e" in c[0] for c in captured), f"must not install editable: {captured}"
    flat = " ".join(output.split())  # rich wraps at 80 columns
    assert "has no pyproject.toml" in flat and "the project root" in flat, flat
    assert "ai-hats config set --channel local --path" in flat
    assert "installing edge" in flat
    assert (project / PROJECT_CONFIG).read_text() == before, "the yaml is the user's — untouched"


def test_update_local_detected_editable_wins_over_the_project_root(tmp_path, monkeypatch):
    """The install this process runs from is never clobbered by an edge fallback."""
    project = _setup_channel_env(tmp_path, "local")
    checkout = tmp_path / "dev" / "ai-hats"
    checkout.mkdir(parents=True)
    (checkout / "pyproject.toml").write_text('[project]\nname = "ai-hats"\n')
    monkeypatch.setenv(ENV_AI_HATS_INIT_SRC, str(checkout))

    exit_code, output, captured = _invoke_update(
        [], run_check_return=None, tmp_path=tmp_path, project=project
    )

    assert exit_code == 0, output
    editable = [c[0] for c in captured if c[0][:3] == ("uv", "pip", "install") and "-e" in c[0]]
    assert [c[-1] for c in editable] == [str(checkout)], captured


def test_check_exits_one_with_the_harness_row_for_a_local_source_that_cannot_install(
    tmp_path, monkeypatch
):
    project = _local_no_source(tmp_path, monkeypatch)

    exit_code, output, _ = _invoke_update(
        ["--check"], run_check_return=None, tmp_path=tmp_path, project=project
    )

    assert exit_code == 1, output
    flat = " ".join(output.split())  # rich wraps at 80 columns
    assert "BROKEN harness" in flat, flat
    assert "ai-hats config set --channel local --path" in flat


def test_update_refuses_to_replace_an_editable_install_it_cannot_resolve(tmp_path, monkeypatch):
    """Review F3: the edge fallback is only for a non-editable install. Running
    from an editable checkout whose configured source has a problem, `self update`
    refuses with the fix instead of installing edge over the developer's tree."""
    project = _setup_channel_env(tmp_path, "local", extra="  path: /nonexistent/checkout\n")
    _seed_healthy_layers(project)
    monkeypatch.delenv(ENV_AI_HATS_INIT_SRC, raising=False)
    monkeypatch.setattr(
        "ai_hats.cli.maintenance._is_editable_install",
        lambda: (True, "file:///Users/dev/ai-hats"),
    )

    exit_code, output, captured = _invoke_update(
        [], run_check_return=None, tmp_path=tmp_path, project=project
    )

    assert exit_code == 2, output
    assert not _install_called(captured) and not any("-e" in c[0] for c in captured), captured
    flat = " ".join(output.split())  # rich wraps at 80 columns
    assert "does not exist" in flat and "harness.path" in flat, flat
    assert "editable" in flat and "refus" in flat
    assert "ai-hats config set --channel local --path" in flat


def test_update_local_consumer_root_with_its_own_pyproject_is_healed(tmp_path, monkeypatch):
    """Review F1/M1: a consumer project that is itself a Python project must not
    have its own package installed editable into the tool venv."""
    project = _local_no_source(tmp_path, monkeypatch)
    (project / "pyproject.toml").write_text('[project]\nname = "consumer"\n')

    exit_code, output, captured = _invoke_update(
        [], run_check_return=None, tmp_path=tmp_path, project=project
    )

    assert exit_code == 0, output
    assert _install_called(captured) and not any("-e" in c[0] for c in captured), captured
    assert "names 'consumer', not ai-hats" in " ".join(output.split())  # rich wraps at 80


def test_update_edge_repo_that_is_a_path_without_ai_hats_refuses_before_uv(tmp_path, monkeypatch):
    """Review F2/S3: an edge repo given as a path is judged by identity before any
    install; a missing path is named as missing, never as offline."""
    monkeypatch.delenv(ENV_REPO_URL, raising=False)
    notpy = tmp_path / "gitrepo-notpy"
    notpy.mkdir()
    project = _setup_channel_env(tmp_path, "edge", extra=f"  repo: {notpy}\n")
    _seed_healthy_layers(project)

    exit_code, output, captured = _invoke_update(
        [], run_check_return=None, tmp_path=tmp_path, project=project
    )

    assert exit_code == 1, output  # the install-failure exit, as uv's refusal was
    assert not _install_called(captured), captured
    flat = " ".join(output.split())  # rich wraps at 80 columns
    assert "has no pyproject.toml" in flat and "harness.repo" in flat, flat
    assert "offline" not in flat
    assert "ai-hats config set --channel edge --repo" in flat


# ---------- HATS-595: --check layer triage ----------


MANAGED_HOOK_NAME = "safety-guard-safety_gate.py"


def _seed_healthy_layers(project: Path) -> None:
    """Materialize every layer path ``triage`` checks."""
    ai_hats = project / ".agent" / "ai-hats"
    (ai_hats / "tracker" / "backlog").mkdir(parents=True)
    (ai_hats / "user-rules").mkdir()
    (ai_hats / "library").mkdir(parents=True)


def test_check_exits_zero_on_healthy_install(tmp_path: Path) -> None:
    project = _setup_update_test_env(tmp_path)
    _seed_healthy_layers(project)

    with patch("ai_hats.cli._entry.resolve_project_from_cwd", return_value=_project_value(project)):
        result = CliRunner().invoke(update, ["--check"])

    assert result.exit_code == 0, result.output
    assert "MANAGED" in result.output


def test_check_exits_one_and_names_remediation_when_library_missing(tmp_path: Path) -> None:
    project = _setup_update_test_env(tmp_path)
    _seed_healthy_layers(project)
    shutil.rmtree(project / ".agent" / "ai-hats" / "library")

    with patch("ai_hats.cli._entry.resolve_project_from_cwd", return_value=_project_value(project)):
        result = CliRunner().invoke(update, ["--check"])

    assert result.exit_code == 1, result.output
    assert "ai-hats self init" in result.output


def test_check_stays_zero_on_warn_only_drift(tmp_path: Path) -> None:
    """A venv behind upstream is a warning, not a broken layer (HATS-595)."""
    project = _setup_update_test_env(tmp_path)
    _seed_healthy_layers(project)
    _seed_update_cache(project)

    with patch("ai_hats.cli._entry.resolve_project_from_cwd", return_value=_project_value(project)):
        result = CliRunner().invoke(update, ["--check"])

    assert result.exit_code == 0, result.output


def test_check_writes_nothing(tmp_path: Path) -> None:
    project = _setup_update_test_env(tmp_path)
    _seed_healthy_layers(project)
    before = {p: p.stat().st_mtime_ns for p in project.rglob("*") if p.is_file()}

    with patch("ai_hats.cli._entry.resolve_project_from_cwd", return_value=_project_value(project)):
        CliRunner().invoke(update, ["--check"])

    after = {p: p.stat().st_mtime_ns for p in project.rglob("*") if p.is_file()}
    assert after == before


@pytest.mark.parametrize("flag", ["--revision", "--force-downgrade", "--force"])
def test_check_refuses_mutating_flags(tmp_path: Path, flag: str) -> None:
    project = _setup_update_test_env(tmp_path)
    _seed_healthy_layers(project)
    args = ["--check", flag] + (["v1.0.0"] if flag == "--revision" else [])

    with patch("ai_hats.cli._entry.resolve_project_from_cwd", return_value=_project_value(project)):
        result = CliRunner().invoke(update, args)

    assert result.exit_code == 2, result.output


def test_update_reverifies_and_reports_layers_still_broken(tmp_path: Path, monkeypatch) -> None:
    """A layer the bump did not restore is named after the update (HATS-595).

    No separate heal step exists: ``do_bump`` → ``_refresh`` already rebuilds
    the MANAGED layer. The update only re-verifies and reports.
    """
    project = _setup_channel_env(tmp_path, "local", extra="  path: .\n")
    _seed_healthy_layers(project)
    shutil.rmtree(project / ".agent" / "ai-hats" / "library")

    monkeypatch.setattr("shutil.which", lambda _n: "/usr/bin/uv")
    with (
        patch("ai_hats.cli._entry.resolve_project_from_cwd", return_value=_project_value(project)),
        patch(
            "subprocess.run",
            side_effect=lambda args, **kw: _make_completed(list(args), returncode=0),
        ),
    ):
        result = CliRunner().invoke(update, [])

    assert result.exit_code == 0, result.output
    assert "Still broken:" in result.output
    assert "library" in result.output


def test_update_reports_layers_restored_by_the_bump(tmp_path: Path, monkeypatch) -> None:
    project = _setup_channel_env(tmp_path, "local", extra="  path: .\n")
    _seed_healthy_layers(project)
    library = project / ".agent" / "ai-hats" / "library"
    shutil.rmtree(library)

    def fake_run(args, **kw):
        library.mkdir(parents=True, exist_ok=True)  # stand-in for the bump
        return _make_completed(list(args), returncode=0)

    monkeypatch.setattr("shutil.which", lambda _n: "/usr/bin/uv")
    with (
        patch("ai_hats.cli._entry.resolve_project_from_cwd", return_value=_project_value(project)),
        patch("subprocess.run", side_effect=fake_run),
    ):
        result = CliRunner().invoke(update, [])

    assert result.exit_code == 0, result.output
    assert "Layers restored:" in result.output
    assert "Still broken:" not in result.output


def test_check_exits_one_when_a_declared_hook_is_missing(tmp_path: Path) -> None:
    """The HATS-595 blocker, as a test (HATS-1163): a script referenced in settings
    is absent on disk, where the triage reports BROKEN hook refs."""
    project = _setup_update_test_env(tmp_path)
    _seed_healthy_layers(project)
    claude_dir = project / ".claude"
    claude_dir.mkdir(parents=True)
    (claude_dir / "settings.json").write_text(
        json.dumps(
            {
                "hooks": {
                    "PreToolUse": [
                        {
                            "matcher": "*",
                            "hooks": [
                                {
                                    "type": "command",
                                    "command": "/path/to/nonexistent_hook_script.sh",
                                }
                            ],
                        }
                    ]
                }
            }
        ),
        encoding="utf-8",
    )

    with patch("ai_hats.cli._entry.resolve_project_from_cwd", return_value=_project_value(project)):
        result = CliRunner().invoke(update, ["--check"])

    assert result.exit_code == 1, result.output
    assert "nonexistent_hook_script.sh" in result.output
    assert "ai-hats self init" in result.output
