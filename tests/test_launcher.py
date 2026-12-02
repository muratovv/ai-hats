"""Tests for scripts/ai-hats-launcher (HATS-339).

Strategy: spawn the launcher via subprocess against fixture-built fake
venv layouts. No real `uv pip install` (network + slow); uv is stubbed
via PATH prepend where the launcher's heal would invoke it (HATS-763).
"""

from __future__ import annotations

import os
import stat
import subprocess
from pathlib import Path

import pytest
from ai_hats.constants import ENV_REPO_URL
from ai_hats.paths import ENV_AI_HATS_VENV, PROJECT_CONFIG


pytestmark = pytest.mark.integration


REPO_ROOT = Path(__file__).resolve().parent.parent
LAUNCHER = REPO_ROOT / "scripts" / "ai-hats-launcher"


# ---------- helpers ----------


def _make_executable(path: Path) -> None:
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _fake_venv(venv_path: Path, *, ai_hats_echo: str = "ai-hats-stub") -> None:
    """Build a venv layout that satisfies the launcher's pre-checks.

    HATS-790 (Alt 5): there is no bin/ai-hats console script. The launcher
    probes usability with `bin/python -c "import ai_hats"` and dispatches with
    `bin/python -m ai_hats <argv>`. So the single bin/python stub emulates BOTH:
      - `python -c "import ai_hats"` → exit 0 (package importable / healthy);
      - `python -m ai_hats <argv>`   → echoes ``ai_hats_echo`` plus the argv,
        replacing what the old bin/ai-hats stub used to print.
    Any other `python …` invocation (e.g. the heal's bare `python`) exits 0.
    """
    bindir = venv_path / "bin"
    bindir.mkdir(parents=True, exist_ok=True)

    python_stub = bindir / "python"
    python_stub.write_text(
        "#!/usr/bin/env bash\n"
        '# -c "import ai_hats" → importability probe (healthy venv)\n'
        'if [[ "${1:-}" == "-c" ]]; then exit 0; fi\n'
        "# -m ai_hats <argv> → the package dispatch (echo label + argv)\n"
        'if [[ "${1:-}" == "-m" && "${2:-}" == "ai_hats" ]]; then\n'
        "    shift 2\n"
        f'    echo "{ai_hats_echo}: $*"\n'
        "    exit 0\n"
        "fi\n"
        "exit 0\n"
    )
    _make_executable(python_stub)


def _fake_uv_with_venv_creator(stub_dir: Path) -> Path:
    """Create a `uv` stub emulating the launcher's heal (HATS-763).

    HATS-790 (Alt 5): no bin/ai-hats console script — the launcher probes
    importability via `python -c "import ai_hats"` and dispatches via
    `python -m ai_hats <argv>`. So the bin/python this stub drops emulates BOTH
    (mirrors _fake_venv): `-c` → exit 0 (import ok); `-m ai_hats <argv>` → echo
    "venv-ai-hats: <argv>" so the downstream HATS-337 heal-then-delegate is
    observable; anything else → exit 0.

    Handles the two uv calls the launcher's heal_if_needed makes:
      - `uv venv [--python <ver>] <target>` → builds <target>/bin/python (the
        dual-mode stub above), so the post-heal importability probe passes.
      - `uv pip install … --python <venv>/bin/python <target>` → records args to
        <venv>/pip_called. Covers both the PEP 508 "ai-hats @ url" and bare
        local-path target forms. (No bin/ai-hats is created — importability is
        the signal now, and the bin/python stub already reports it.)
    Returns the directory to prepend to PATH.
    """
    stub_dir.mkdir(parents=True, exist_ok=True)
    uv = stub_dir / "uv"
    uv.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "${1:-}" == "venv" ]]; then\n'
        '    target="${@: -1}"\n'  # last arg is the venv dir
        '    mkdir -p "$target/bin"\n'
        "    cat > \"$target/bin/python\" <<'PY'\n"
        "#!/usr/bin/env bash\n"
        'if [[ "${1:-}" == "-c" ]]; then exit 0; fi\n'
        'if [[ "${1:-}" == "-m" && "${2:-}" == "ai_hats" ]]; then\n'
        "    shift 2\n"
        '    echo "venv-ai-hats: $*"\n'
        "    exit 0\n"
        "fi\n"
        "exit 0\n"
        "PY\n"
        '    chmod +x "$target/bin/python"\n'
        "    exit 0\n"
        "fi\n"
        'if [[ "${1:-}" == "pip" && "${2:-}" == "install" ]]; then\n'
        '    pyexe=""; prev=""\n'
        '    for a in "$@"; do [[ "$prev" == "--python" ]] && pyexe="$a"; prev="$a"; done\n'
        '    venv="$(dirname "$(dirname "$pyexe")")"\n'
        '    printf "%s\\n" "$@" > "$venv/pip_called"\n'
        "    exit 0\n"
        "fi\n"
        "exit 0\n"
    )
    _make_executable(uv)
    return stub_dir


def _run(args, *, cwd, env=None):
    base_env = os.environ.copy()
    # Default: clean AI_HATS_VENV unless caller explicitly sets it.
    base_env.pop(ENV_AI_HATS_VENV, None)
    if env:
        base_env.update(env)
    return subprocess.run(
        [str(LAUNCHER), *args],
        cwd=str(cwd),
        env=base_env,
        capture_output=True,
        text=True,
    )


# ---------- venv resolution (no self update) ----------


def test_resolve_default_no_yaml_no_env_missing_venv(tmp_path):
    """Fresh project (no ai-hats.yaml), default venv missing → exit 1 with a
    bootstrap hint pointing at `self init` (which now creates the venv +
    configures), NOT `self update` (HATS-612)."""
    res = _run(["status"], cwd=tmp_path)
    assert res.returncode == 1
    assert "venv missing at" in res.stderr
    assert ".agent/ai-hats/.venv" in res.stderr
    assert "ai-hats self init" in res.stderr
    assert "self update" not in res.stderr


def test_fallback_hint_is_update_when_yaml_present(tmp_path):
    """Initialized project (ai-hats.yaml present) whose default venv is missing
    → heal-recovery hint stays `self update`, not a re-init (HATS-612)."""
    (tmp_path / PROJECT_CONFIG).write_text(
        "schema_version: 4\nai_hats_dir: .agent/ai-hats\nprovider: claude\n"
    )
    res = _run(["status"], cwd=tmp_path)
    assert res.returncode == 1
    assert "venv missing at" in res.stderr
    assert "ai-hats self update" in res.stderr
    assert "self init" not in res.stderr


def test_resolve_default_with_healthy_venv_execs_stub(tmp_path):
    """Default venv exists → launcher execs <venv>/bin/python -m ai_hats with argv."""
    venv = tmp_path / ".agent" / "ai-hats" / ".venv"
    _fake_venv(venv, ai_hats_echo="default-stub")
    res = _run(["status", "--verbose"], cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "default-stub: status --verbose" in res.stdout


def test_resolve_yaml_relative_venv_path(tmp_path):
    """yaml.venv_path relative → resolved against $(pwd)."""
    venv = tmp_path / "myvenv"
    _fake_venv(venv, ai_hats_echo="rel-stub")
    (tmp_path / PROJECT_CONFIG).write_text(
        "schema_version: 4\nai_hats_dir: .agent/ai-hats\nvenv_path: myvenv\nprovider: claude\n"
    )
    res = _run(["whoami"], cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "rel-stub: whoami" in res.stdout


def test_resolve_schema5_local_yaml_venv(tmp_path):
    """Schema 5 <ai_hats_dir>/local.yaml venv: is honoured by the launcher."""
    venv = tmp_path / "schema5-venv"
    _fake_venv(venv, ai_hats_echo="s5-stub")
    base = tmp_path / ".custom-ah"
    base.mkdir(parents=True)
    (tmp_path / PROJECT_CONFIG).write_text(
        "schema_version: 5\nai_hats_dir: .custom-ah\nprovider: claude\n"
    )
    (base / "local.yaml").write_text("active: assistant\nvenv: schema5-venv\n")
    res = _run(["whoami"], cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "s5-stub: whoami" in res.stdout


def test_resolve_yaml_absolute_venv_path(tmp_path):
    """yaml.venv_path absolute → used as-is."""
    venv = tmp_path / "abs-venv"
    _fake_venv(venv, ai_hats_echo="abs-stub")
    (tmp_path / PROJECT_CONFIG).write_text(
        f"schema_version: 4\nai_hats_dir: .agent/ai-hats\nvenv_path: {venv}\nprovider: claude\n"
    )
    res = _run(["xx"], cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "abs-stub: xx" in res.stdout


def test_resolve_yaml_with_inline_comment_stripped(tmp_path):
    """yaml.venv_path with trailing `# comment` → comment dropped."""
    venv = tmp_path / "commented"
    _fake_venv(venv, ai_hats_echo="cmt-stub")
    (tmp_path / PROJECT_CONFIG).write_text(
        "schema_version: 4\nai_hats_dir: .agent/ai-hats\n"
        "venv_path: commented  # my override\nprovider: claude\n"
    )
    res = _run(["x"], cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "cmt-stub: x" in res.stdout


def test_env_overrides_yaml(tmp_path):
    """AI_HATS_VENV beats yaml.venv_path."""
    yaml_venv = tmp_path / "from-yaml"
    env_venv = tmp_path / "from-env"
    _fake_venv(yaml_venv, ai_hats_echo="yaml-stub")
    _fake_venv(env_venv, ai_hats_echo="env-stub")
    (tmp_path / PROJECT_CONFIG).write_text(
        "schema_version: 4\nai_hats_dir: .agent/ai-hats\nvenv_path: from-yaml\nprovider: claude\n"
    )
    res = _run(["whoami"], cwd=tmp_path, env={ENV_AI_HATS_VENV: str(env_venv)})
    assert res.returncode == 0, res.stderr
    assert "env-stub: whoami" in res.stdout


# ---------- self update branches ----------


def test_self_update_creates_default_when_missing(tmp_path):
    """Default venv missing → heal creates venv + bare-installs ai-hats,
    then delegates to <venv>/bin/python -m ai_hats for the rich python self update."""
    stub_dir = _fake_uv_with_venv_creator(tmp_path / "fake-bin")
    env = {"PATH": f"{stub_dir}:{os.environ['PATH']}"}
    res = _run(["self", "update"], cwd=tmp_path, env=env)
    assert res.returncode == 0, f"rc={res.returncode}\nstderr={res.stderr}\nstdout={res.stdout}"

    default_venv = tmp_path / ".agent" / "ai-hats" / ".venv"
    assert (default_venv / "bin" / "python").is_file()
    # Heal phase: bare pip install (no --upgrade — that's python's job).
    pip_marker = default_venv / "pip_called"
    assert pip_marker.is_file()
    text = pip_marker.read_text()
    assert "install" in text
    assert "ai-hats @" in text
    assert "--upgrade" not in text  # bare install only; python self update adds --reinstall
    # Delegate phase: <venv>/bin/python -m ai_hats called with original argv.
    assert "venv-ai-hats: self update" in res.stdout


def test_self_init_creates_default_when_missing(tmp_path):
    """Fresh project, default venv missing → `self init` heals (creates venv +
    bare-installs ai-hats), then delegates to <venv>/bin/python -m ai_hats so init
    can configure the project in one command — no separate `self update` first
    (HATS-612)."""
    stub_dir = _fake_uv_with_venv_creator(tmp_path / "fake-bin")
    env = {"PATH": f"{stub_dir}:{os.environ['PATH']}"}
    res = _run(["self", "init", "-r", "assistant", "-p", "claude"], cwd=tmp_path, env=env)
    assert res.returncode == 0, f"rc={res.returncode}\nstderr={res.stderr}\nstdout={res.stdout}"

    default_venv = tmp_path / ".agent" / "ai-hats" / ".venv"
    assert (default_venv / "bin" / "python").is_file()
    # Heal phase: bare pip install (no --upgrade).
    pip_marker = default_venv / "pip_called"
    assert pip_marker.is_file()
    assert "install" in pip_marker.read_text()
    # Delegate phase: <venv>/bin/python -m ai_hats called with the original `self init` argv.
    assert "venv-ai-hats: self init -r assistant -p claude" in res.stdout


def test_self_update_recreates_broken_default(tmp_path):
    """Default venv dir exists but bin/python missing → heal recreates +
    bare-installs, then delegates to python self update."""
    venv = tmp_path / ".agent" / "ai-hats" / ".venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "marker_old").write_text("pre-existing")
    stub_dir = _fake_uv_with_venv_creator(tmp_path / "fake-bin")
    env = {"PATH": f"{stub_dir}:{os.environ['PATH']}"}
    res = _run(["self", "update"], cwd=tmp_path, env=env)
    assert res.returncode == 0, res.stderr
    assert (venv / "bin" / "python").is_file()
    assert not (venv / "marker_old").exists(), "broken venv was not wiped"
    assert "recreating" in res.stderr
    assert "venv-ai-hats: self update" in res.stdout


def test_self_update_refuses_recreate_override(tmp_path):
    """Override venv broken → exits 1 with user-owned explanation."""
    override = tmp_path / "user-venv"
    override.mkdir()  # exists but no bin/python — broken
    (tmp_path / PROJECT_CONFIG).write_text(
        f"schema_version: 4\nai_hats_dir: .agent/ai-hats\nvenv_path: {override}\nprovider: claude\n"
    )
    res = _run(["self", "update"], cwd=tmp_path)
    assert res.returncode == 1
    assert "override venv" in res.stderr
    assert str(override) in res.stderr
    assert "user-owned" in res.stderr


def test_self_update_with_local_path_repo_url(tmp_path):
    """AI_HATS_REPO_URL без `://` (local path) → pip gets bare path, not the
    PEP 508 `ai-hats @ <path>` form (which requires a URL scheme and would
    fail pip install)."""
    stub_dir = _fake_uv_with_venv_creator(tmp_path / "fake-bin")
    fake_repo = tmp_path / "local-repo"
    fake_repo.mkdir()
    (fake_repo / "pyproject.toml").write_text('[project]\nname = "ai-hats"\n')  # it IS the source
    env = {
        "PATH": f"{stub_dir}:{os.environ['PATH']}",
        ENV_REPO_URL: str(fake_repo),
    }
    res = _run(["self", "update"], cwd=tmp_path, env=env)
    assert res.returncode == 0, res.stderr
    pip_marker = tmp_path / ".agent" / "ai-hats" / ".venv" / "pip_called"
    assert pip_marker.is_file()
    text = pip_marker.read_text()
    assert str(fake_repo) in text
    # local path target — bare path, not the PEP 508 `name @ url` form.
    assert "ai-hats @" not in text


def test_self_update_channel_local_heals_editable(tmp_path):
    """HATS-766: `channel: local` → heal installs EDITABLE (`-e <path>`),
    mirroring maintenance._run_editable_update, not a non-editable PIP_TARGET
    snapshot that would clobber the dev working-tree install."""
    stub_dir = _fake_uv_with_venv_creator(tmp_path / "fake-bin")
    src = tmp_path / "src-tree"
    src.mkdir()
    (src / "pyproject.toml").write_text('[project]\nname = "ai-hats"\n')
    (tmp_path / PROJECT_CONFIG).write_text(
        "schema_version: 4\nai_hats_dir: .agent/ai-hats\nprovider: claude\n"
        f"harness:\n  channel: local\n  path: {src}\n"
    )
    env = {"PATH": f"{stub_dir}:{os.environ['PATH']}"}
    res = _run(["self", "update"], cwd=tmp_path, env=env)
    assert res.returncode == 0, res.stderr
    text = (tmp_path / ".agent" / "ai-hats" / ".venv" / "pip_called").read_text()
    lines = text.splitlines()
    assert "-e" in lines, f"editable flag missing from heal install: {lines}"
    assert str(src) in text, f"editable target path missing: {text}"
    assert "ai-hats @" not in text, "channel:local must not heal the PEP508 url form"


def test_self_update_channel_local_default_path_is_editable(tmp_path):
    """HATS-766: `channel: local` with no explicit `path` → editable install of
    the project root (the resolve_channel default), still `-e` — when that root
    is an installable project (the ai-hats checkout's own shape)."""
    stub_dir = _fake_uv_with_venv_creator(tmp_path / "fake-bin")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "ai-hats"\n')
    (tmp_path / PROJECT_CONFIG).write_text(
        "schema_version: 4\nai_hats_dir: .agent/ai-hats\nprovider: claude\n"
        "harness:\n  channel: local\n"
    )
    env = {"PATH": f"{stub_dir}:{os.environ['PATH']}"}
    res = _run(["self", "update"], cwd=tmp_path, env=env)
    assert res.returncode == 0, res.stderr
    text = (tmp_path / ".agent" / "ai-hats" / ".venv" / "pip_called").read_text()
    assert "-e" in text.splitlines(), f"editable flag missing (default path): {text}"
    assert "ai-hats @" not in text


def test_self_update_channel_local_without_source_heals_from_the_pip_target(tmp_path):
    """`channel: local` whose source is not an installable project (no `path`,
    a project root without pyproject.toml/setup.py) heals the venv from the
    PIP_TARGET instead of failing the recreate on uv's refusal, and stderr
    names the one command that fixes the config."""
    stub_dir = _fake_uv_with_venv_creator(tmp_path / "fake-bin")
    (tmp_path / PROJECT_CONFIG).write_text(
        "schema_version: 4\nai_hats_dir: .agent/ai-hats\nprovider: claude\n"
        "harness:\n  channel: local\n"
    )
    env = {"PATH": f"{stub_dir}:{os.environ['PATH']}"}
    res = _run(["self", "update"], cwd=tmp_path, env=env)
    assert res.returncode == 0, res.stderr
    text = (tmp_path / ".agent" / "ai-hats" / ".venv" / "pip_called").read_text()
    assert "-e" not in text.splitlines(), f"an uninstallable source must not be -e'd: {text}"
    assert "ai-hats @" in text, "the heal falls back to the PIP_TARGET form"
    assert "is not an ai-hats source" in res.stderr, res.stderr
    assert f"{tmp_path} is not an ai-hats source" in res.stderr, (
        f"the resolved dir, not <project>/.: {res.stderr}"
    )
    assert "ai-hats config set --channel local --path" in res.stderr, res.stderr


def test_self_update_channel_local_consumer_root_with_a_pyproject_is_not_a_source(tmp_path):
    """Review F1/F4: a consumer project with its own pyproject is installable
    but is not ai-hats; the heal must not -e it into the tool venv."""
    stub_dir = _fake_uv_with_venv_creator(tmp_path / "fake-bin")
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "consumer"\n')
    (tmp_path / PROJECT_CONFIG).write_text(
        "schema_version: 4\nai_hats_dir: .agent/ai-hats\nprovider: claude\n"
        "harness:\n  channel: local\n"
    )
    env = {"PATH": f"{stub_dir}:{os.environ['PATH']}"}
    res = _run(["self", "update"], cwd=tmp_path, env=env)
    assert res.returncode == 0, res.stderr
    text = (tmp_path / ".agent" / "ai-hats" / ".venv" / "pip_called").read_text()
    assert "-e" not in text.splitlines(), f"a consumer root must not be -e'd: {text}"
    assert "ai-hats @" in text
    assert "is not an ai-hats source" in res.stderr and "consumer" in res.stderr, res.stderr


def test_self_update_edge_pip_target_that_is_a_path_without_ai_hats_fails_loud(tmp_path):
    """Review F2/M6: a local AI_HATS_REPO_URL that is not the ai-hats source is
    named before uv is asked, with the fix."""
    stub_dir = _fake_uv_with_venv_creator(tmp_path / "fake-bin")
    notpy = tmp_path / "gitrepo-notpy"
    notpy.mkdir()
    (tmp_path / PROJECT_CONFIG).write_text(
        "schema_version: 4\nai_hats_dir: .agent/ai-hats\nprovider: claude\n"
        "harness:\n  channel: edge\n"
    )
    env = {"PATH": f"{stub_dir}:{os.environ['PATH']}", ENV_REPO_URL: str(notpy)}
    res = _run(["self", "update"], cwd=tmp_path, env=env)
    assert res.returncode == 1, res.stderr
    assert not (tmp_path / ".agent" / "ai-hats" / ".venv" / "pip_called").exists(), (
        "uv must not be asked to install a dir that is not ai-hats"
    )
    assert "is not an ai-hats source" in res.stderr and str(notpy) in res.stderr, res.stderr
    assert "AI_HATS_REPO_URL" in res.stderr, res.stderr


def test_self_update_channel_edge_heals_non_editable(tmp_path):
    """HATS-766 branch boundary: `channel: edge` keeps the non-editable
    PIP_TARGET rebuild — only `local` heals editable."""
    stub_dir = _fake_uv_with_venv_creator(tmp_path / "fake-bin")
    (tmp_path / PROJECT_CONFIG).write_text(
        "schema_version: 4\nai_hats_dir: .agent/ai-hats\nprovider: claude\n"
        "harness:\n  channel: edge\n"
    )
    env = {"PATH": f"{stub_dir}:{os.environ['PATH']}"}
    res = _run(["self", "update"], cwd=tmp_path, env=env)
    assert res.returncode == 0, res.stderr
    text = (tmp_path / ".agent" / "ai-hats" / ".venv" / "pip_called").read_text()
    assert "-e" not in text.splitlines(), f"edge must not heal editable: {text}"
    assert "ai-hats @" in text, "edge heals the PEP508 git+https url form"


def test_self_update_in_healthy_venv_delegates_to_python(tmp_path):
    """Healthy venv → heal is a no-op (no pip_called marker), launcher
    delegates straight to <venv>/bin/python -m ai_hats for the rich python self
    update."""
    venv = tmp_path / ".agent" / "ai-hats" / ".venv"
    _fake_venv(venv, ai_hats_echo="healthy-ai-hats")
    res = _run(["self", "update"], cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    # Heal must NOT have called pip — venv was already healthy.
    assert not (venv / "pip_called").exists(), "heal should be a no-op on healthy venv"
    # Delegation happened — python ai-hats receives original argv.
    assert "healthy-ai-hats: self update" in res.stdout


# ---------- exec fall-through edge cases ----------


def test_exec_fails_when_ai_hats_not_importable(tmp_path):
    """Venv has python but ai_hats is not importable → friendly error, exit 1.

    HATS-790: the missing-binary guard became an importability probe — a venv
    whose `python -c "import ai_hats"` fails (package not installed into it) is
    rejected with the same friendly bootstrap hint, replacing the old
    `bin/ai-hats`-existence check."""
    venv = tmp_path / ".agent" / "ai-hats" / ".venv"
    (venv / "bin").mkdir(parents=True)
    python_stub = venv / "bin" / "python"
    # `-c "import ai_hats"` → exit 1 (NOT importable); everything else exit 0.
    python_stub.write_text(
        '#!/usr/bin/env bash\nif [[ "${1:-}" == "-c" ]]; then exit 1; fi\nexit 0\n'
    )
    _make_executable(python_stub)
    res = _run(["status"], cwd=tmp_path)
    assert res.returncode == 1
    # HATS-895 wording: probe covers the whole workspace, message names the CLI.
    assert "the ai-hats CLI is not importable" in res.stderr
    # Fresh project (no ai-hats.yaml) → bootstrap hint is `self init` (HATS-612).
    assert "ai-hats self init" in res.stderr


# ---------- HATS-647: versioned blue-green resolution + pin-at-spawn ----------


def _versions_layout(project_dir, sha, *, ai_hats_echo="ver-stub", make_dir=True, pointer=True):
    """Seed <project>/.agent/ai-hats/versions/<sha>/ (a fake venv) + current pointer."""
    versions = project_dir / ".agent" / "ai-hats" / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    if make_dir:
        _fake_venv(versions / sha, ai_hats_echo=ai_hats_echo)
    if pointer:
        (versions / "current").write_text(f"{sha}\n")
    return versions


def test_resolve_versions_current_pointer(tmp_path):
    """Valid versions/current → launcher execs versions/<sha>/bin/python -m ai_hats."""
    _versions_layout(tmp_path, "cafef00d", ai_hats_echo="ver-stub")
    res = _run(["status"], cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "ver-stub: status" in res.stdout


def test_versions_dangling_pointer_falls_back_to_legacy(tmp_path):
    """current points at a missing versions/<sha>/ → legacy .venv is used."""
    _versions_layout(tmp_path, "deadbeef", make_dir=False)  # pointer only, no dir
    _fake_venv(tmp_path / ".agent" / "ai-hats" / ".venv", ai_hats_echo="legacy-stub")
    res = _run(["status"], cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "legacy-stub: status" in res.stdout


def test_versions_incomplete_venv_falls_back_to_legacy(tmp_path):
    """current → versions/<sha>/ that exists but is broken (no bin/python, e.g. a
    host python upgrade dangling the interpreter) → legacy .venv is used
    (self-heal preserved; does not dead-end). HATS-790: usability keys on
    bin/python, not the removed bin/ai-hats console script."""
    versions = tmp_path / ".agent" / "ai-hats" / "versions"
    (versions / "deadbeef" / "bin").mkdir(parents=True)  # dir present, no bin/python
    (versions / "current").write_text("deadbeef\n")
    _fake_venv(tmp_path / ".agent" / "ai-hats" / ".venv", ai_hats_echo="legacy-stub")
    res = _run(["status"], cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "legacy-stub: status" in res.stdout


def test_versions_multiline_pointer_does_not_forge_sha(tmp_path):
    """A multi-line pointer must NOT be squashed into a single fake sha; the
    first line ('cafe') has no matching dir → legacy .venv fallback."""
    versions = tmp_path / ".agent" / "ai-hats" / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    _fake_venv(versions / "cafef00d", ai_hats_echo="ver-stub")  # the squashed name
    (versions / "current").write_text("cafe\nf00d\n")
    _fake_venv(tmp_path / ".agent" / "ai-hats" / ".venv", ai_hats_echo="legacy-stub")
    res = _run(["status"], cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "legacy-stub: status" in res.stdout
    assert "ver-stub" not in res.stdout


def test_versions_corrupt_pointer_falls_back_to_legacy(tmp_path):
    """Pointer content with a path separator never escapes → legacy .venv."""
    versions = tmp_path / ".agent" / "ai-hats" / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    (versions / "current").write_text("../escape\n")
    _fake_venv(tmp_path / ".agent" / "ai-hats" / ".venv", ai_hats_echo="legacy-stub")
    res = _run(["status"], cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert "legacy-stub: status" in res.stdout


def test_env_venv_beats_versions_current(tmp_path):
    """Explicit AI_HATS_VENV wins over a valid versions/current (HATS-339 override)."""
    _versions_layout(tmp_path, "cafef00d", ai_hats_echo="ver-stub")
    env_venv = tmp_path / "user-owned"
    _fake_venv(env_venv, ai_hats_echo="env-stub")
    res = _run(["status"], cwd=tmp_path, env={ENV_AI_HATS_VENV: str(env_venv)})
    assert res.returncode == 0, res.stderr
    assert "env-stub: status" in res.stdout


def test_pin_exports_resolved_versioned_venv(tmp_path):
    """pin-at-spawn: the resolved versions/<sha> path is exported as AI_HATS_VENV
    so descendants inherit the exact same venv for the whole run."""
    versions = tmp_path / ".agent" / "ai-hats" / "versions"
    versions.mkdir(parents=True, exist_ok=True)
    sha = "cafef00d"
    _fake_venv(versions / sha)
    # Overwrite the python stub so the `-m ai_hats` dispatch echoes the inherited
    # pin (the importability probe `-c` still passes). HATS-790: dispatch is now
    # `python -m ai_hats`, not the removed bin/ai-hats console script.
    stub = versions / sha / "bin" / "python"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "${1:-}" == "-c" ]]; then exit 0; fi\n'
        'echo "PIN=$AI_HATS_VENV"\n'
        "exit 0\n"
    )
    _make_executable(stub)
    (versions / "current").write_text(f"{sha}\n")
    res = _run(["status"], cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    assert f"PIN={versions / sha}" in res.stdout


def test_self_update_reports_probe_reason(tmp_path):
    """HATS-1119: probe failure reason is printed when recreating default venv."""
    stub_dir = _fake_uv_with_venv_creator(tmp_path / "fake-bin")
    env = {"PATH": f"{stub_dir}:{os.environ['PATH']}"}
    res = _run(["self", "update"], cwd=tmp_path, env=env)
    assert res.returncode == 0, res.stderr
    assert "interpreter missing at" in res.stderr
    assert "recreating" in res.stderr


def test_self_update_fails_on_pip_install_error(tmp_path):
    """HATS-1119: heal aborts if `uv pip install` fails."""
    stub_dir = tmp_path / "fake-bin"
    stub_dir.mkdir(parents=True, exist_ok=True)
    uv = stub_dir / "uv"
    uv.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "${1:-}" == "venv" ]]; then\n'
        '    target="${@: -1}"\n'
        '    mkdir -p "$target/bin"\n'
        '    touch "$target/bin/python"\n'
        '    chmod +x "$target/bin/python"\n'
        "    exit 0\n"
        "fi\n"
        'if [[ "${1:-}" == "pip" && "${2:-}" == "install" ]]; then\n'
        "    exit 1\n"
        "fi\n"
        "exit 0\n"
    )
    _make_executable(uv)
    env = {"PATH": f"{stub_dir}:{os.environ['PATH']}"}
    res = _run(["self", "update"], cwd=tmp_path, env=env)
    assert res.returncode == 1
    assert "failed to install into recreated venv" in res.stderr


def test_self_update_fails_if_post_recreate_probe_fails(tmp_path):
    """HATS-1119: heal aborts if probe_imports fails post-recreate."""
    stub_dir = tmp_path / "fake-bin"
    stub_dir.mkdir(parents=True, exist_ok=True)
    uv = stub_dir / "uv"
    uv.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "${1:-}" == "venv" ]]; then\n'
        '    target="${@: -1}"\n'
        '    mkdir -p "$target/bin"\n'
        "    cat > \"$target/bin/python\" <<'PY'\n"
        "#!/usr/bin/env bash\n"
        'if [[ "${1:-}" == "-c" ]]; then echo "failed importing ai_hats.cli: module missing"; exit 1; fi\n'
        "PY\n"
        '    chmod +x "$target/bin/python"\n'
        "    exit 0\n"
        "fi\n"
        "exit 0\n"
    )
    _make_executable(uv)
    env = {"PATH": f"{stub_dir}:{os.environ['PATH']}"}
    res = _run(["self", "update"], cwd=tmp_path, env=env)
    assert res.returncode == 1
    assert "recreated venv" in res.stderr
    assert "is still broken" in res.stderr
    assert "failed importing ai_hats.cli: module missing" in res.stderr


def test_launcher_probe_fails_on_missing_first_party_entry_point_attribute(tmp_path):
    """HATS-1118: launcher probe_imports fails fast when ep.load() raises an AttributeError for a first-party entry point."""
    venv = tmp_path / "venv"
    bindir = venv / "bin"
    bindir.mkdir(parents=True, exist_ok=True)

    python_stub = bindir / "python"
    python_stub.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "${1:-}" == "-c" ]]; then\n'
        "    echo \"failed loading entry point 'gemini' (ai_hats.providers:GeminiProvider): AttributeError\" >&2\n"
        "    exit 1\n"
        "fi\n"
        "exit 0\n"
    )
    _make_executable(python_stub)

    env = {
        **os.environ,
        ENV_AI_HATS_VENV: str(venv),
    }

    res = _run(["status"], cwd=tmp_path, env=env)
    assert res.returncode == 1
    assert "failed loading entry point" in res.stderr


# ---------- foreign session pin: the envelope leaves with the pin ----------


_ENVELOPE = ("AI_HATS_SESSION_IDENTITY", "AI_HATS_SESSION_ID", "AI_HATS_ROLE")


def _env_dumping_venv(venv_path: Path) -> None:
    """A healthy fake venv whose `python -m ai_hats` prints the AI_HATS_* env it
    was exec'd with — what the python entry would resolve the project from."""
    bindir = venv_path / "bin"
    bindir.mkdir(parents=True, exist_ok=True)
    stub = bindir / "python"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'if [[ "${1:-}" == "-c" ]]; then exit 0; fi\n'
        'if [[ "${1:-}" == "-m" && "${2:-}" == "ai_hats" ]]; then\n'
        "    env | grep '^AI_HATS_' | sort\n"
        "    exit 0\n"
        "fi\n"
        "exit 0\n"
    )
    _make_executable(stub)


def _run_scrubbed(args, *, cwd: Path, env: dict) -> subprocess.CompletedProcess:
    """The launcher with NO inherited AI_HATS_* (the test runner may itself be a
    session) plus exactly ``env``."""
    base = {k: v for k, v in os.environ.items() if not k.startswith("AI_HATS_")}
    base.update(env)
    return subprocess.run(
        [str(LAUNCHER), *args], cwd=str(cwd), env=base, capture_output=True, text=True
    )


def _pinned_session(project: Path, venv: Path) -> dict:
    return {
        ENV_AI_HATS_VENV: str(venv),
        "AI_HATS_PROJECT_DIR": str(project),
        "AI_HATS_SESSION_IDENTITY": '{"id":"s1","project_dir":"%s","v":1}' % project,
        "AI_HATS_SESSION_ID": "s1",
        "AI_HATS_ROLE": "maintainer",
    }


def test_foreign_pin_drops_the_session_envelope_with_it(tmp_path):
    """A pin the launcher declares foreign carries the session's envelope, and
    the python entry resolves the project from that envelope — so re-pinning
    AI_HATS_PROJECT_DIR alone changed nothing. The envelope leaves with the pin."""
    project_a = tmp_path / "a"
    project_b = tmp_path / "b"
    project_b.mkdir()
    _env_dumping_venv(project_b / ".agent" / "ai-hats" / ".venv")

    res = _run_scrubbed(
        ["status"],
        cwd=project_b,
        env=_pinned_session(project_a, project_a / ".agent" / "ai-hats" / ".venv"),
    )

    assert res.returncode == 0, res.stderr
    assert "foreign to" in res.stderr, res.stderr
    seen = dict(line.split("=", 1) for line in res.stdout.splitlines())
    assert seen["AI_HATS_PROJECT_DIR"] == str(project_b)
    assert seen[ENV_AI_HATS_VENV] == str(project_b / ".agent" / "ai-hats" / ".venv")
    assert not set(_ENVELOPE) & set(seen), f"envelope survived the foreign pin: {seen}"


def test_same_project_pin_keeps_the_session_envelope(tmp_path):
    """The positive control: a pin that matches the project is not foreign, and
    the launcher touches none of the envelope."""
    project_b = tmp_path / "b"
    b_venv = project_b / ".agent" / "ai-hats" / ".venv"
    _env_dumping_venv(b_venv)

    res = _run_scrubbed(["status"], cwd=project_b, env=_pinned_session(project_b, b_venv))

    assert res.returncode == 0, res.stderr
    assert "foreign to" not in res.stderr, res.stderr
    seen = dict(line.split("=", 1) for line in res.stdout.splitlines())
    for key in _ENVELOPE:
        assert seen[key] == _pinned_session(project_b, b_venv)[key]


# ---------- the project is the nearest onboarded dir above cwd, not cwd ----------


def test_launcher_resolves_the_project_from_a_subdirectory(tmp_path):
    """HATS-2002: from `<root>/a/b` the launcher must answer for `<root>` — the
    python side walks up to the nearest `.agent/` or `ai-hats.yaml`; the launcher
    used `$(pwd)` and bootstrapped a stray project in the subdirectory."""
    root = tmp_path / "root"
    sub = root / "a" / "b"
    sub.mkdir(parents=True)
    (root / "ai-hats.yaml").write_text("schema_version: 4\nai_hats_dir: .agent/ai-hats\n")
    _env_dumping_venv(root / ".agent" / "ai-hats" / ".venv")

    res = _run_scrubbed(["status"], cwd=sub, env={})

    assert res.returncode == 0, res.stderr
    seen = dict(line.split("=", 1) for line in res.stdout.splitlines())
    assert seen["AI_HATS_PROJECT_DIR"] == str(root), seen
    assert seen[ENV_AI_HATS_VENV] == str(root / ".agent" / "ai-hats" / ".venv"), seen
    assert not (sub / ".agent").exists(), "a stray project was bootstrapped in the subdirectory"


def test_launcher_keeps_a_bare_directory_as_the_project(tmp_path):
    """The walk-up stops at the first marker; a dir with none above it is a fresh
    project (the `self init` premise), not an error."""
    bare = tmp_path / "bare"
    bare.mkdir()
    _env_dumping_venv(bare / ".agent" / "ai-hats" / ".venv")

    res = _run_scrubbed(["status"], cwd=bare, env={})

    assert res.returncode == 0, res.stderr
    seen = dict(line.split("=", 1) for line in res.stdout.splitlines())
    assert seen["AI_HATS_PROJECT_DIR"] == str(bare), seen


def test_launcher_ignores_bare_dot_agent_in_parent(tmp_path):
    """HATS-2210: a foreign ~/.agent dir without ai-hats/ must not capture child projects."""
    parent = tmp_path / "home"
    (parent / ".agent").mkdir(parents=True)
    bare_child = parent / "dev" / "fresh"
    bare_child.mkdir(parents=True)

    # Non-init command (`status`): walk-up runs, must ignore bare parent/.agent/.
    res_status = _run_scrubbed(["status"], cwd=bare_child, env={})
    assert res_status.returncode == 1
    assert str(bare_child / ".agent" / "ai-hats" / ".venv") in res_status.stderr
    assert str(parent / ".agent" / "ai-hats" / ".venv") not in res_status.stderr

    # `self init` in bare_child must create venv in bare_child, not parent.
    stub_dir = _fake_uv_with_venv_creator(tmp_path / "fake-bin")
    env = {"PATH": f"{stub_dir}:{os.environ['PATH']}"}
    res = _run_scrubbed(["self", "init", "-p", "claude"], cwd=bare_child, env=env)

    assert res.returncode == 0, res.stderr
    assert (bare_child / ".agent" / "ai-hats" / ".venv" / "bin" / "python").is_file()
    assert not (parent / ".agent" / "ai-hats").exists()


def test_launcher_walk_up_stops_at_git_dir_boundary(tmp_path):
    """An un-onboarded git repo must not walk past its own .git/ into an onboarded parent."""
    parent = tmp_path / "home"
    (parent / ".agent" / "ai-hats").mkdir(parents=True)
    (parent / "ai-hats.yaml").write_text("schema_version: 4\nai_hats_dir: .agent/ai-hats\n")
    _env_dumping_venv(parent / ".agent" / "ai-hats" / ".venv")

    repo = parent / "dev" / "fresh-repo"
    (repo / ".git").mkdir(parents=True)
    sub = repo / "src"
    sub.mkdir()

    res = _run_scrubbed(["status"], cwd=sub, env={})

    assert res.returncode == 1
    assert str(sub) in res.stderr
    assert str(parent / ".agent" / "ai-hats" / ".venv") not in res.stderr


def test_self_init_never_walks_up_into_onboarded_parent(tmp_path):
    """`self init` anchors strictly at cwd even beneath an onboarded parent with no .git."""
    parent = tmp_path / "parent"
    (parent / ".agent" / "ai-hats").mkdir(parents=True)
    (parent / "ai-hats.yaml").write_text("schema_version: 4\nai_hats_dir: .agent/ai-hats\n")
    _env_dumping_venv(parent / ".agent" / "ai-hats" / ".venv")

    child = parent / "new-project"
    child.mkdir()
    stub_dir = _fake_uv_with_venv_creator(tmp_path / "fake-bin")
    env = {"PATH": f"{stub_dir}:{os.environ['PATH']}"}

    res = _run_scrubbed(["self", "init", "-p", "claude"], cwd=child, env=env)

    assert res.returncode == 0, res.stderr
    assert (child / ".agent" / "ai-hats" / ".venv" / "bin" / "python").is_file()
    assert "venv-ai-hats: self init -p claude" in res.stdout


def test_foreign_session_envelope_dropped_even_without_project_dir_pin(tmp_path):
    """A stale AI_HATS_SESSION_IDENTITY pointing at another project is dropped even
    when AI_HATS_PROJECT_DIR was unset."""
    project_a = tmp_path / "a"
    project_b = tmp_path / "b"
    project_b.mkdir()
    _env_dumping_venv(project_b / ".agent" / "ai-hats" / ".venv")

    env = {
        "AI_HATS_SESSION_IDENTITY": '{"id":"s1","project_dir":"%s","v":1}' % project_a,
        "AI_HATS_SESSION_ID": "s1",
        "AI_HATS_ROLE": "maintainer",
    }
    res = _run_scrubbed(["status"], cwd=project_b, env=env)

    assert res.returncode == 0, res.stderr
    assert "session envelope is pinned to project" in res.stderr
    seen = dict(line.split("=", 1) for line in res.stdout.splitlines())
    assert seen["AI_HATS_PROJECT_DIR"] == str(project_b)
    assert not set(_ENVELOPE) & set(seen), f"envelope survived without pin: {seen}"
