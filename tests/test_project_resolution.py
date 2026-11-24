"""The composition root reads the config once and refuses what it cannot honour —
and the two announced degradations the diagnostic and repair commands resolve
through instead; ``Project.venv`` follows the launcher's chain (HATS-1606 / HATS-1883
/ HATS-1894)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from ai_hats.cli._entry import project_at
from ai_hats.config.project import ProjectConfig, ProjectConfigError
from ai_hats.paths import ENV_AI_HATS_VENV, PROJECT_CONFIG
from ai_hats_core.layout import ProjectLayout


@pytest.fixture()
def future_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An onboarded project whose config schema is from the future."""
    monkeypatch.delenv("AI_HATS_DIR", raising=False)
    monkeypatch.delenv("AI_HATS_PROJECT_DIR", raising=False)
    (tmp_path / ".agent" / "ai-hats").mkdir(parents=True)
    (tmp_path / "ai-hats.yaml").write_text("schema_version: 99\nai_hats_dir: .agent/custom\n")
    return tmp_path


def test_sanctioned_reader_refuses_future_schema(future_project: Path) -> None:
    """Positive control: fail-loud-on-newer works where it is implemented."""
    with pytest.raises(ProjectConfigError):
        ProjectConfig.from_yaml(future_project / "ai-hats.yaml")


def test_project_root_refuses_future_schema_too(future_project: Path) -> None:
    """The closed bypass: no path can be taken from a config the system just
    declared unreadable — the root refuses with the SAME family as from_yaml."""
    with pytest.raises(ProjectConfigError):
        project_at(future_project, os.environ)


@pytest.fixture()
def unreadable_project(tmp_path: Path) -> Path:
    """An onboarded project whose config will not parse — the shape that reached
    `self update` as a traceback."""
    (tmp_path / ".agent" / "ai-hats").mkdir(parents=True)
    (tmp_path / "ai-hats.yaml").write_text("manage_gitignore: not-a-bool\n")
    return tmp_path


def test_lenient_anchors_at_the_start_when_nothing_resolves(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`config status` answers "what am I running" before init, and says which
    directory it is answering for."""
    from ai_hats.cli._entry import resolve_project, resolve_project_lenient
    from ai_hats_core.layout import ProjectNotFoundError

    bare = tmp_path / "bare"
    bare.mkdir()

    with pytest.raises(ProjectNotFoundError):  # positive control: strict still refuses
        resolve_project(start=bare, environ={})

    project = resolve_project_lenient(start=bare, environ={})

    assert project.layout.root == bare
    assert "no ai-hats project above" in capsys.readouterr().err


def test_lenient_falls_back_to_defaults_when_the_config_will_not_load(
    unreadable_project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """`self update` repairs a project whose config is the broken thing — and
    names the file it could not read."""
    from ai_hats.cli._entry import resolve_project, resolve_project_lenient

    with pytest.raises(ProjectConfigError):  # positive control
        resolve_project(start=unreadable_project, environ={})

    project = resolve_project_lenient(start=unreadable_project, environ={})

    assert project.layout.root == unreadable_project
    assert project.config == ProjectConfig()
    err = capsys.readouterr().err
    assert str(unreadable_project / "ai-hats.yaml") in err
    assert "will not load" in err


# ---------- Project.venv: env (pin-scoped) > yaml > versions/current > default ----------


def _seed_version(project: Path, sha: str, *, make_dir: bool = True) -> None:
    """versions/current -> <sha>; with ``make_dir`` a usable venv sits behind it."""
    versions = ProjectLayout.at(project).versions
    versions.root.mkdir(parents=True, exist_ok=True)
    if make_dir:
        (versions.dir(sha) / "bin").mkdir(parents=True)
        (versions.dir(sha) / "bin" / "python").write_text("#!/bin/sh\n")
        versions.sentinel(sha).write_text("")
    versions.current_pointer.write_text(f"{sha}\n")


@pytest.fixture(autouse=True)
def _no_venv_env(monkeypatch):
    monkeypatch.delenv(ENV_AI_HATS_VENV, raising=False)
    monkeypatch.delenv("AI_HATS_PROJECT_DIR", raising=False)


# -- cwd: the entry point resolves it once, with the root -------------------


def _linked_worktree(tmp_path: Path) -> tuple[Path, Path]:
    """An onboarded main checkout and a linked worktree standing beside it."""
    main = tmp_path / "main"
    wt_git = main / ".git" / "worktrees" / "x"
    wt_git.mkdir(parents=True)
    (wt_git / "commondir").write_text("../..\n")
    (main / ".agent" / "ai-hats").mkdir(parents=True)
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {wt_git}\n")
    return main.resolve(), wt.resolve()


def test_the_entry_keeps_the_worktree_it_stood_in(tmp_path: Path) -> None:
    """The defect: a session launched from a task worktree resolved the main
    checkout as its root, and the root was all that survived — so finalize
    looked for the surface's record where the surface never ran."""
    from ai_hats.cli._entry import resolve_project

    main, wt = _linked_worktree(tmp_path)

    layout = resolve_project(wt, {}).layout

    assert (layout.root, layout.cwd) == (main, wt)


def test_the_entry_reads_the_process_cwd_and_survives_losing_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """With no ``start`` the entry point reads the process cwd — its job, so the
    one ``chdir`` here is the test's input, not a seam the code should have.
    Then the same process loses that directory under it (a hook whose worktree
    was torn down): inside a session the root comes from the envelope, and the
    layout stands at the root and says so, rather than raising."""
    from ai_hats.cli._entry import resolve_project
    from ai_hats.session_identity import SessionIdentity

    main, wt = _linked_worktree(tmp_path)
    monkeypatch.chdir(wt)

    live = resolve_project(None, {}).layout
    assert (live.root, live.cwd) == (main, wt)

    env = SessionIdentity(
        id="s1", role="r", provider="claude", project_dir=main, session_dir=main / "s"
    ).to_env()
    wt.joinpath(".git").unlink()
    wt.rmdir()
    with caplog.at_level("WARNING"):
        dead = resolve_project(None, env).layout

    assert (dead.root, dead.cwd) == (main, main)
    assert any("cwd" in rec.getMessage() for rec in caplog.records)


def test_project_at_stands_at_the_root_it_is_handed(tmp_path: Path) -> None:
    (tmp_path / ".agent" / "ai-hats").mkdir(parents=True)
    assert project_at(tmp_path, {}).layout.cwd == tmp_path


def test_project_venv_default(tmp_path):
    """No env, no yaml, no version → <base>/.venv."""
    assert project_at(tmp_path, os.environ).venv == tmp_path / ".agent" / "ai-hats" / ".venv"


def test_project_venv_yaml_relative(tmp_path):
    """yaml.venv_path relative → resolved against the project root."""
    (tmp_path / PROJECT_CONFIG).write_text(
        "schema_version: 4\nai_hats_dir: .agent/ai-hats\nvenv_path: .venv\nprovider: claude\n"
    )
    assert project_at(tmp_path, os.environ).venv == tmp_path / ".venv"


def test_project_venv_yaml_absolute(tmp_path):
    """yaml.venv_path absolute → returned as-is."""
    abs_target = tmp_path / "shared-venv"
    (tmp_path / PROJECT_CONFIG).write_text(
        f"schema_version: 4\nai_hats_dir: .agent/ai-hats\nvenv_path: {abs_target}\nprovider: claude\n"
    )
    assert project_at(tmp_path, os.environ).venv == abs_target


def test_project_venv_schema5_local_yaml(tmp_path):
    """Schema 5 resolves venv from <ai_hats_dir>/local.yaml (relative & absolute)."""
    base = tmp_path / ".agent" / "ai-hats"
    base.mkdir(parents=True)
    (tmp_path / PROJECT_CONFIG).write_text(
        "schema_version: 5\nai_hats_dir: .agent/ai-hats\nprovider: claude\n"
    )
    (base / "local.yaml").write_text("venv: .venv\n")
    assert project_at(tmp_path, os.environ).venv == tmp_path / ".venv"

    abs_target = tmp_path / "shared-venv"
    (base / "local.yaml").write_text(f"venv: {abs_target}\n")
    assert project_at(tmp_path, os.environ).venv == abs_target


def test_project_venv_env_overrides_yaml(tmp_path, monkeypatch):
    """AI_HATS_VENV env beats yaml.venv_path."""
    (tmp_path / PROJECT_CONFIG).write_text(
        "schema_version: 4\nai_hats_dir: .agent/ai-hats\nvenv_path: .venv\nprovider: claude\n"
    )
    override = tmp_path / "env-override"
    monkeypatch.setenv(ENV_AI_HATS_VENV, str(override))
    assert project_at(tmp_path, os.environ).venv == override


def test_project_venv_env_expands_user(tmp_path, monkeypatch):
    """AI_HATS_VENV with ~ gets expanded."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv(ENV_AI_HATS_VENV, "~/my-venv")
    assert project_at(tmp_path / "project", os.environ).venv == tmp_path / "my-venv"


def test_project_venv_resolves_versioned(tmp_path):
    """No env/yaml override + valid versions/current → versions/<sha>/."""
    _seed_version(tmp_path, "cafef00d")
    assert project_at(tmp_path, os.environ).venv == ProjectLayout.at(tmp_path).versions.dir(
        "cafef00d"
    )


def test_project_venv_dangling_pointer_falls_back_to_default(tmp_path):
    """Dangling versions/current → the default venv (lazy migration keeps working)."""
    _seed_version(tmp_path, "deadbeef", make_dir=False)
    assert project_at(tmp_path, os.environ).venv == ProjectLayout.at(tmp_path).default_venv


def test_project_venv_unusable_version_falls_back_to_default(tmp_path):
    """A pointer at a version without its sentinel is not followed."""
    _seed_version(tmp_path, "abc123")
    ProjectLayout.at(tmp_path).versions.sentinel("abc123").unlink()
    assert project_at(tmp_path, os.environ).venv == ProjectLayout.at(tmp_path).default_venv


def test_project_venv_env_override_beats_versions(tmp_path, monkeypatch):
    """Explicit AI_HATS_VENV wins over a valid versions/current (HATS-339 override)."""
    _seed_version(tmp_path, "cafef00d")
    override = tmp_path / "user-owned-venv"
    monkeypatch.setenv(ENV_AI_HATS_VENV, str(override))
    assert project_at(tmp_path, os.environ).venv == override


# -- a writer under a live session refuses a cwd in another project ----------


def _envelope_for(main: Path) -> dict[str, str]:
    from ai_hats.session_identity import SessionIdentity

    return SessionIdentity(
        id="s1", role="r", provider="claude", project_dir=main, session_dir=main / "s"
    ).to_env()


def test_a_writer_refuses_a_foreign_cwd_under_the_envelope(tmp_path: Path) -> None:
    """The defect: ``cd other && ai-hats config set -r X`` inside a session wrote
    X into the SESSION's ai-hats.yaml — the envelope wins the root (ADR-0024)
    and nothing said which project was edited."""
    import click

    from ai_hats.cli._entry import resolve_project

    main, _ = _linked_worktree(tmp_path)
    other = tmp_path / "other"
    (other / ".agent" / "ai-hats").mkdir(parents=True)

    with pytest.raises(click.ClickException) as excinfo:
        resolve_project(other, _envelope_for(main), writes=True)

    message = str(excinfo.value)
    assert str(main) in message and str(other.resolve()) in message
    assert "AI_HATS_SESSION_IDENTITY" in message


def test_a_writer_in_a_worktree_of_the_session_project_passes(tmp_path: Path) -> None:
    from ai_hats.cli._entry import resolve_project

    main, wt = _linked_worktree(tmp_path)

    assert resolve_project(wt, _envelope_for(main), writes=True).layout.root == main


def test_a_writer_under_no_project_at_all_passes(tmp_path: Path) -> None:
    from ai_hats.cli._entry import resolve_project

    main, _ = _linked_worktree(tmp_path)
    nowhere = tmp_path / "scratch"
    nowhere.mkdir()

    assert resolve_project(nowhere, _envelope_for(main), writes=True).layout.root == main


def test_a_reader_in_another_project_still_answers_the_envelope(tmp_path: Path) -> None:
    from ai_hats.cli._entry import resolve_project

    main, _ = _linked_worktree(tmp_path)
    other = tmp_path / "other"
    (other / ".agent" / "ai-hats").mkdir(parents=True)

    assert resolve_project(other, _envelope_for(main)).layout.root == main
