"""e2e fixtures — shared across the directory.

* ``requires_claude_auth`` — skip-marker: ``claude`` binary on PATH +
  ``claude --version`` exits 0 + the surface's own readiness probe
  (``claude auth status``, offline) finds nothing blocking.
* ``requires_agy_auth`` — skip-marker: ``agy`` binary on PATH +
  ``agy --version`` and a bounded live turn exit 0.
* ``repo_root`` — single source of truth for repo path math.
* ``checkout_bin`` — a PATH entry carrying every consent-wrapped surface
  (``ai-hats``, ``rack``) as a shim over the interpreter under test. Lead a
  session ``PATH`` with THIS, not with one binary's parent directory: a
  surface the entry lacks is silently served by the ambient PATH, which in a
  worktree is another checkout (HATS-1847). ``ai_hats_shim`` is the
  ``ai-hats`` entry of this directory.
* ``tmp_project`` — generic role-less project for subprocess-only
  tests against the ``ai-hats`` CLI. Function-scoped. Returns a
  :class:`tests.e2e._helpers.project.Project`.
* ``tmp_venv_project`` — launcher-tier project backed by a real
  ai-hats venv built once per test module. **Function-scoped Project
  on top of a module-scoped venv build** — multiple tests in the
  same file share the (~30-60s) venv build cost, but each test
  receives a fresh project directory that points at the shared venv
  via ``AI_HATS_VENV``. Tests can mutate their own project freely;
  they MUST NOT mutate the shared venv (no rm -rf, no pip uninstall).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import pytest
from ai_hats.paths import ENV_AI_HATS_VENV, PROJECT_CONFIG
from ai_hats.constants import ENV_REPO_URL, ENV_SKIP_RETRO

# Make ``_helpers`` importable as a flat package, rooted at tests/e2e/.
# pytest doesn't treat tests/e2e/ as a package (no ``__init__.py`` at
# the tests/ level — keeps regular tests/ flat-discovery happy), so we
# wire sys.path manually rather than relative-import.
sys.path.insert(0, str(Path(__file__).resolve().parent))


REPO_ROOT = Path(__file__).resolve().parent.parent.parent
# HATS-790: the ``bin/ai-hats`` console-script generator was removed, so e2e
# tests can no longer point at a ``<venv>/bin/ai-hats`` executable. The
# ``checkout_bin`` session fixture (below) materialises real shims that exec the
# dev venv's ``python -m <module>`` (the editable build under test).


@pytest.fixture(autouse=True)
def _scrub_redirect_env(monkeypatch):
    """HATS-685: strip python/ai_hats *redirect* vars from ``os.environ`` for
    every e2e test, so a subprocess env built via ``os.environ.copy()``
    exercises the REAL installed ``ai_hats`` — not the source tree that an
    inherited ``PYTHONPATH`` (the worktree test workaround, and what
    ``ai-hats wt exec`` sets) would redirect it to. Without this, the launcher's
    ``self init`` subprocess imports ``ai_hats`` (and, post-HATS-876,
    ``ai_hats_library``) from ``src`` instead of the install, so the run no longer
    tests the packaged artefact (pre-HATS-876 this failed loud — built-in roles
    vanished with "Role 'assistant' not found").

    Deliberate ``PYTHONPATH=src`` tests are unaffected: they re-set ``PYTHONPATH``
    explicitly after copying env, so a scrubbed ``os.environ`` yields exactly the
    clean ``PYTHONPATH=src`` they want. Denylist + rationale: ``_helpers/env.py``.
    """
    from _helpers.env import ENV_DENYLIST

    for key in ENV_DENYLIST:
        # tests/conftest.py:_isolate_ai_hats_user_home already pinned this to tmp_path; unsetting leaks ~/.ai-hats
        if key == "AI_HATS_USER_HOME":
            continue
        monkeypatch.delenv(key, raising=False)


#: Where a test's sessions land: its project at the root of ``tmp_path`` or one or two levels down.
_JOURNALS = tuple(
    f"{depth}.agent/ai-hats/sessions/runs/*/events.jsonl" for depth in ("", "*/", "*/*/")
)


@pytest.fixture(autouse=True)
def _one_fact_one_event(request):
    """Every journal a test leaves records each fact once: a second producer of
    one fact is a defect in whichever mode wrote it (ADR-0038 D4)."""
    yield
    if "tmp_path" not in request.fixturenames:
        return
    from _helpers.one_producer import journal_duplicates

    root = request.getfixturevalue("tmp_path")
    found = {
        str(path.relative_to(root)): dups
        for pattern in _JOURNALS
        for path in root.glob(pattern)
        if (dups := journal_duplicates(path))
    }
    assert not found, f"a fact recorded twice: {found}"


@pytest.fixture(autouse=True)
def _no_session_reviewer(monkeypatch):
    """Every session an e2e test starts finalizes without spawning a real session
    reviewer; a test that wants one passes ``HATS_SKIP_RETRO=""`` in its own env.
    Per test, not per session: a session-scoped setenv outlives the e2e tests
    and reaches the unit tests that share the worker."""
    monkeypatch.setenv(ENV_SKIP_RETRO, "1")


@pytest.fixture(autouse=True)
def _no_session_reviewer_spawned(request, tmp_path):
    """Fail a test whose session really started a session reviewer without asking to.

    The guard above holds only on the env doors we know of; this turns a door
    that drops it into a red test instead of a silent paid claude run."""
    yield
    if request.node.get_closest_marker("spawns_reviewer"):
        return
    from _helpers.retro_tripwire import reviewer_spawns

    spawned = reviewer_spawns(tmp_path)
    if spawned:
        pytest.fail(
            "a session this test started spawned a real session reviewer, a paid claude "
            "run that outlives the test:\n  "
            + "\n  ".join(spawned)
            + f"\nIts env lost {ENV_SKIP_RETRO}=1: build it from os.environ, clean_env() or "
            "the HITL allowlist (see _no_session_reviewer in tests/e2e/conftest.py). "
            "A test that means to run the reviewer carries @pytest.mark.spawns_reviewer.",
            pytrace=False,
        )


_trace_lock = threading.Lock()
_in_traced_run = threading.local()


@pytest.fixture(autouse=True)
def _trace_e2e_subprocesses(request, monkeypatch):
    """Step 1 equivalence harness (HATS-1497): record subprocess spawns to AI_HATS_E2E_TRACE."""
    trace_path = os.environ.get("AI_HATS_E2E_TRACE")
    if not trace_path:
        return

    seq = 0

    def _record(args, cwd, env, rc):
        nonlocal seq
        seq += 1
        argv_clean = [str(a) for a in (args if isinstance(args, (list, tuple)) else [args])]
        env_delta = {}
        if env is not None:
            for k, v in env.items():
                if os.environ.get(k) != v:
                    env_delta[k] = str(v)
        rec = {
            "nodeid": request.node.nodeid,
            "seq": seq,
            "argv": argv_clean,
            "cwd": str(cwd) if cwd else str(Path.cwd()),
            "env_delta": env_delta,
            "returncode": rc,
        }
        with _trace_lock:
            with open(trace_path, "a") as f:
                f.write(json.dumps(rec) + "\n")

    orig_run = subprocess.run

    def traced_run(*args, **kwargs):
        _in_traced_run.active = True
        try:
            res = orig_run(*args, **kwargs)
        finally:
            _in_traced_run.active = False
        cmd_args = args[0] if args else kwargs.get("args")
        cwd = kwargs.get("cwd")
        env = kwargs.get("env")
        _record(cmd_args, cwd, env, res.returncode)
        return res

    orig_popen_init = subprocess.Popen.__init__

    def traced_popen_init(self, *args, **kwargs):
        orig_popen_init(self, *args, **kwargs)
        if getattr(_in_traced_run, "active", False):
            return
        cmd_args = args[0] if args else kwargs.get("args")
        cwd = kwargs.get("cwd")
        env = kwargs.get("env")
        orig_wait = self.wait

        def traced_wait(*wargs, **wkwargs):
            rc = orig_wait(*wargs, **wkwargs)
            if not getattr(self, "_traced_recorded", False):
                self._traced_recorded = True
                _record(cmd_args, cwd, env, rc)
            return rc

        self.wait = traced_wait
        orig_comm = self.communicate

        def traced_comm(*cargs, **ckwargs):
            res = orig_comm(*cargs, **ckwargs)
            if not getattr(self, "_traced_recorded", False):
                self._traced_recorded = True
                _record(cmd_args, cwd, env, self.returncode)
            return res

        self.communicate = traced_comm

    monkeypatch.setattr(subprocess, "run", traced_run)
    monkeypatch.setattr(subprocess.Popen, "__init__", traced_popen_init)


# HATS-678 / HATS-771: cap on how many INSTALL-heavy e2e tests (~26 across 21
# files doing a real ``uv pip install``) may run concurrently under the gate's
# ``-n8 --dist=loadgroup``. ``_install_heavy_group_map`` round-robins their
# FILES into this many fixed xdist groups so ``loadgroup`` runs at most
# ``INSTALL_HEAVY_GROUPS`` at once; light tests keep per-file groups.
# Origin: uncapped pip-era index contention caused network-reset / timeout
# flakes (HATS-676). Under uv (HATS-763) the warm global cache makes contention
# near-zero, so the default is relaxed to 8 (inert on the -n8 gate); the cap is
# RETAINED as the cold-cache / degraded-network safety valve — set
# ``AI_HATS_E2E_INSTALL_HEAVY_GROUPS=<lower>`` to re-throttle. Raw A/B numbers:
# HATS-771 work_log.
INSTALL_HEAVY_GROUPS = int(os.environ.get("AI_HATS_E2E_INSTALL_HEAVY_GROUPS", "8"))


def _install_heavy_group_map(install_heavy_files, k):  # noqa: ANN001, ANN202
    """Round-robin sorted install-heavy files into ``k`` fixed xdist groups.

    Returns ``{file: "install_heavy_<n>"}``. Pure + deterministic (``sorted`` →
    stable order → ``i % k``; no clock/random) so it is unit-testable without
    pytest internals — see ``tests/e2e_harness/test_install_heavy_sharding.py``. File
    granularity (not per-test) keeps every test of an install-heavy file in ONE
    group, so a module-scoped own-build fixture (e.g. ``private_launcher``)
    never rebuilds across workers.

    Fail-under-revert: collapse this to per-file groups (drop the call in the
    hook) → install-heavy items fan back out to ``nworkers`` concurrent installs.
    """
    return {f: f"install_heavy_{i % k}" for i, f in enumerate(sorted(install_heavy_files))}


def pytest_collection_modifyitems(config, items):  # noqa: ANN001, ANN201
    """Assign xdist scheduling groups for ``--dist=loadgroup``.

    The collection policy has these goals under parallel runs:

    * **live providers → one worker per provider + deselect markers.** Tests
      gated by ``requires_claude_auth`` or ``requires_agy_auth`` receive the
      matching marker and xdist group, so external sessions are selectable and
      cannot fan out concurrently (HATS-583, HATS-589, HATS-1767).
    * **install-heavy → ``INSTALL_HEAVY_GROUPS`` capped groups.** Tests tagged
      ``@pytest.mark.install_heavy`` run a real ``uv pip install`` at call time;
      round-robining their files into a small fixed set of groups caps how many
      hit the package index concurrently (HATS-678 — root-fix for the flake
      class HATS-676 quarantined).
    * **everything else → grouped by file.** Mirrors ``--dist=loadfile``
      semantics so module-scoped venv fixtures stay coherent per worker.

    Precedence (xdist groups): live provider → install_heavy → per-file. The
    ``xdist_group`` assignments are consulted only by the ``loadgroup``
    scheduler — under ``loadfile``, ``-n0`` (serial), or no xdist they are
    inert, so this hook is safe in every run mode. The live-provider deselect
    markers are normal markers, honoured by ``-m`` selection in every run mode.

    NOTE (HATS-678 Category A): the per-worker session ``_shared_launcher_venv``
    builds still fire uncapped at session start, but install from the LOCAL repo
    and warm the shared cache once — a far narrower window than the capped class.
    """
    group_for_file = _install_heavy_group_map(
        {
            item.nodeid.split("::", 1)[0]
            for item in items
            if item.get_closest_marker("install_heavy")
        },
        INSTALL_HEAVY_GROUPS,
    )
    for item in items:
        if "requires_claude_auth" in getattr(item, "fixturenames", ()):
            # HATS-583: a real ``live_claude`` deselect marker, consulted in
            # EVERY run mode (serial / loadfile / loadgroup), so a deterministic
            # offline run is just ``-m "not live_claude"``...
            item.add_marker(pytest.mark.live_claude)
            # ...plus the xdist scheduling group (loadgroup-only) that pins the
            # whole live cohort to ONE worker — no N concurrent SDK sessions.
            item.add_marker(pytest.mark.xdist_group("live_claude"))
        elif "requires_agy_auth" in getattr(item, "fixturenames", ()):
            item.add_marker(pytest.mark.live_agy)
            item.add_marker(pytest.mark.xdist_group("live_agy"))
        elif item.get_closest_marker("install_heavy"):
            item.add_marker(pytest.mark.xdist_group(group_for_file[item.nodeid.split("::", 1)[0]]))
        else:
            item.add_marker(pytest.mark.xdist_group(item.nodeid.split("::", 1)[0]))


@pytest.fixture(scope="session")
def repo_root() -> Path:
    """Repo checkout root — single source of truth for path math.

    Session-scoped: the value is a process-wide constant, so promoting
    it lets module-scoped fixtures (``tmp_venv_project``) depend on it.
    """
    return REPO_ROOT


def pytest_configure(config):  # noqa: ANN001, ANN201
    """Remove stale wheel-build artefacts from ``<REPO_ROOT>/build/`` once.

    HATS-568: worktree-tier e2e tests run ``pip install`` against
    ``AI_HATS_REPO_URL=<repo_root>``; pip's bdist_wheel writes into
    ``<repo_root>/build/``. A leftover ``ai_hats-X.Y.devN.dist-info``
    directory from a prior (often interrupted) wheel build causes
    ``[Errno 17] File exists: build/bdist...dist-info`` on the next run.

    HATS-589: this MUST be a ``pytest_configure`` hook, not a session-autouse
    fixture. Under ``pytest -n>1`` the xdist controller never executes test
    items, so a session fixture only ever fires on the *workers* — which now
    build in private clones (:func:`_helpers.repo_src.build_src`) and must NOT
    concurrently rmtree the shared dir. ``pytest_configure`` runs on the
    controller (and on the serial process) BEFORE any worker spawns, so the
    shared ``build/`` is cleaned exactly once, by the one process that should
    do it. Workers (``PYTEST_XDIST_WORKER`` set) skip — they own no shared
    state. Idempotent; cost is one ``rmtree`` (<50ms).
    """
    import os
    import shutil

    if os.environ.get("PYTEST_XDIST_WORKER"):
        return
    build_dir = REPO_ROOT / "build"
    if build_dir.exists():
        shutil.rmtree(build_dir, ignore_errors=True)


def pytest_sessionfinish(session, exitstatus):  # noqa: ANN001, ANN201
    """Reclaim what the per-worker clones left in the shared uv cache.

    Once per session, on the controller (whose ``pytest_sessionfinish`` runs
    after every worker has torn down and exited) or the serial process — never
    on a worker, where eight finalizers would queue on one cache lock. Green
    and red alike: a preserved sandbox is triage material, a cache entry is not.
    Warn-continue — the report goes to the terminal, never to the exit status.
    """
    from _helpers.uv_cache import reclaim, reclaims_at_session_end

    if not reclaims_at_session_end(exitstatus, os.environ):
        return
    print("\n" + "\n".join(f"[uv-cache] {line}" for line in reclaim(REPO_ROOT)))


@pytest.fixture
def requires_claude_auth() -> None:
    """Skip if ``claude`` binary missing, broken, or not logged in.

    ``claude --version`` for the binary, then the surface's own readiness
    probe (``claude auth status`` — offline JSON) for the login: a blocking
    finding skips, a notice (older CLI, no verb) lets the test decide.
    """
    if not shutil.which("claude"):
        pytest.skip("claude binary not found in PATH")
    try:
        cp = subprocess.run(
            ["claude", "--version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"claude --version probe failed: {exc}")
    if cp.returncode != 0:
        pytest.skip(f"claude --version exit {cp.returncode}: {cp.stderr[:200]}")
    from ai_hats_observe.canonical.signals import Blocking

    from ai_hats.surfaces.claude.readiness import readiness_findings

    for finding in readiness_findings(os.environ):
        if isinstance(finding, Blocking):
            pytest.skip(f"claude not ready: {finding.detail}")


@pytest.fixture
def requires_cline_auth() -> None:
    """Skip if ``cline`` binary missing or unauthenticated/unusable (HATS-1087, HATS-1550)."""
    if not shutil.which("cline"):
        pytest.skip("cline binary not found in PATH")
    try:
        cp = subprocess.run(
            ["cline", "--version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"cline --version probe failed: {exc}")
    if cp.returncode != 0:
        pytest.skip(f"cline --version exit {cp.returncode}: {cp.stderr[:200]}")

    try:
        probe = subprocess.run(
            ["cline", "--yolo", "--json", "-t", "5", "Reply OK"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"cline execution probe failed: {exc}")
    probe_output = (probe.stdout or "") + "\n" + (probe.stderr or "")
    if (
        probe.returncode != 0
        or 'finishReason":"error"' in probe_output
        or "Unauthorized" in probe_output
        or "Insufficient balance" in probe_output
        or "Please recharge" in probe_output
        or "re-authenticate" in probe_output
        or "Authentication failed" in probe_output
    ):
        output = probe_output.strip()
        pytest.skip(f"cline auth/execution probe failed: {output[-300:]}")


def _agy_execution_probe(
    agy_bin: str,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> str | None:
    try:
        probe = run(
            [
                agy_bin,
                "--output-format",
                "json",
                "--print-timeout",
                "15s",
                "-p",
                "Reply OK",
            ],
            capture_output=True,
            text=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"agy execution probe failed: {exc}"
    if probe.returncode != 0:
        output = ((probe.stdout or "") + "\n" + (probe.stderr or "")).strip()
        try:
            payload = json.loads(probe.stdout or "")
        except json.JSONDecodeError:
            detail = output[-300:]
        else:
            error = payload.get("error") if isinstance(payload, dict) else None
            detail = error[-300:] if isinstance(error, str) else output[-300:]
        return f"agy auth/execution probe failed: {detail}"
    return None


@pytest.fixture(scope="session")
def requires_agy_auth() -> None:
    """Skip if ``agy`` cannot complete a minimal live turn (HATS-1391, HATS-1820)."""
    agy_bin = shutil.which("agy")
    if not agy_bin:
        pytest.skip("agy binary not found in PATH")
    try:
        cp = subprocess.run(  # noqa: S603 - agy_bin is resolved by shutil.which
            [agy_bin, "--version"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        pytest.skip(f"agy --version probe failed: {exc}")
    if cp.returncode != 0:
        pytest.skip(f"agy --version exit {cp.returncode}: {cp.stderr[:200]}")

    if unavailable := _agy_execution_probe(agy_bin):
        pytest.skip(unavailable)


@pytest.fixture(scope="session")
def checkout_bin(tmp_path_factory) -> Path:
    """A PATH entry where EVERY consent-wrapped surface is the checkout under test.

    Lead ``PATH`` with this directory and a bare ``ai-hats`` or ``rack`` is the
    tree you are testing. Leading with a directory that holds only ONE of them
    hands the rest to the ambient PATH in silence — HATS-1847, where ``rack``
    came from the main checkout's venv while ``PYTHONPATH`` named the worktree's
    ``src``. Which surfaces belong here is ``_helpers.surfaces``, pinned against
    the consent registry by ``tests/e2e_harness/test_checkout_bin.py``.

    Lives in a pytest session tmp dir (NOT ``build/``, which wheel-building e2e
    tests clean). Worktree-portable: the shims exec ``sys.executable`` — pytest's
    own interpreter, and the one the guard called here vouches for.
    """
    _guard_interpreter_matches_checkout()

    from _helpers.surfaces import write_surface_shims

    return write_surface_shims(tmp_path_factory.mktemp("checkout-bin"))


@pytest.fixture(scope="session")
def ai_hats_shim(checkout_bin: Path) -> Path:
    """A real ``ai-hats`` executable for e2e tests (HATS-790: no console script).

    A real file on disk, so it works both for ``Project.run`` AND for tests that
    read ``project.ai_hats_binary`` directly (task-worktree, reflect).
    """
    return checkout_bin / "ai-hats"


def _guard_interpreter_matches_checkout() -> None:
    """Refuse to run e2e against another checkout's editable install (HATS-1218).

    Silent wrong-code is worse than no coverage: the tier goes green on master's
    behaviour while you believe it validated your branch."""
    import os

    from _helpers.env import clean_env
    from _helpers.interpreter import (
        foreign_source_checkout,
        remedy,
        resolve_ai_hats_init,
    )

    resolved = resolve_ai_hats_init(clean_env(os.environ))
    if resolved is None:
        return  # not importable without PYTHONPATH — a different failure, louder downstream
    foreign = foreign_source_checkout(resolved, REPO_ROOT)
    if foreign is not None:
        pytest.fail(remedy(REPO_ROOT, foreign), pytrace=False)


@pytest.fixture
def tmp_project(tmp_path: Path, ai_hats_shim: Path):
    """Role-less ai-hats project + Project driver for CLI subprocess tests.

    Contract:

    * ``ai-hats.yaml`` written with ``provider: claude`` and an empty
      ``library_paths`` (caller adds entries / roles if needed).
    * ``.agent/ai-hats/`` bootstrapped via :class:`ai_hats.assembler.Assembler`.
      No role set — keeps the project deterministic for tests that
      exercise the CLI surface without an active role.
    * Project's ``ai_hats_binary`` points at the dev venv binary
      (resolved via ``sys.executable``'s sibling, NOT the launcher on
      PATH) so tests invoke the local checkout. Worktree-portable.

    Returns a :class:`tests.e2e._helpers.project.Project`. Use
    :meth:`Project.run` for one-shot ``ai-hats <cmd>`` invocations and
    the fluent ``RunResult.expect_*`` verbs for assertions.
    """
    from ai_hats.assembler import Assembler
    from ai_hats.models import ProjectConfig

    from _helpers.git import init_repo
    from _helpers.project import Project

    project_path = tmp_path / "project"
    project_path.mkdir()
    init_repo(project_path, branch="master")
    ProjectConfig(provider="claude", library_paths=[]).save(project_path / PROJECT_CONFIG)
    Assembler(project_path).init()
    return Project(
        path=project_path,
        ai_hats_binary=ai_hats_shim,
    )


@pytest.fixture(scope="session")
def _shared_launcher_venv(tmp_path_factory, repo_root: Path, request):
    """Session-scoped venv build — internal helper for :func:`tmp_venv_project`.

    Builds the launcher + a shared ai-hats venv ONCE per test session
    via :func:`tests.e2e._helpers.venv.build_launcher_venv` (~30-60s on
    cold pip cache). Returns ``(launcher_path, shared_venv_path)``.

    HATS-569: promoted from module to session scope. The 8 consumers of
    :func:`tmp_venv_project` were audited READ-ONLY (each works in its own
    function-scoped ``project_path``), so building once eliminates ~7 redundant
    ~30-60s builds. The no-mutation contract is guarded by
    :func:`test_wave1_venv_tier.test_shared_venv_reused_across_tests`, which
    fails loudly if any test poisons the shared venv.

    HATS-570: a pass-only ``addfinalizer`` ``rmtree``s the heavy work dir when
    no test failed after the venv build (session-scoped delta), else keeps it
    for triage; registered before the skip paths so the empty ``mktemp`` dir is
    reclaimed on skip too.

    Skips the whole session when:

    * ``scripts/install-launcher.sh`` is missing (untrusted checkout)
    * the launcher install or ``self update`` raises
      :class:`subprocess.CalledProcessError` (typically: no network
      and no warm pip cache for transitive deps)
    * the launcher / venv artefacts don't materialise as expected
      (raises :class:`RuntimeError` from the helper)
    """
    import subprocess as _subprocess

    from _helpers.venv import (
        build_launcher_venv,
        network_available,
        venv_unavailable,
    )

    work = tmp_path_factory.mktemp("hats-venv-tier")
    failed_before = request.session.testsfailed

    def _finalize() -> None:
        # Pass-only: reclaim the venv work dir iff no test failed after the
        # venv was built (session-scoped delta — ignores unrelated
        # pre-existing failures). A venv-tier failure keeps it for triage.
        if request.session.testsfailed == failed_before:
            shutil.rmtree(work, ignore_errors=True)
        else:
            print(f"\n[venv-tier] failures after build — venv preserved: {work}")

    request.addfinalizer(_finalize)

    # HATS-645: every "cannot build the venv" exit routes through
    # ``venv_unavailable`` — a graceful ``skip`` locally, but a ``fail`` when the
    # master gate exports AI_HATS_E2E_REQUIRE_VENV=1 (a silent skip there is the
    # false-green that let master ship with real e2e failures).
    if not network_available():
        venv_unavailable("pip not on PATH — cannot build launcher venv")
    try:
        return build_launcher_venv(work, repo_root)
    except FileNotFoundError as exc:
        venv_unavailable(f"install-launcher.sh missing: {exc}")
    except _subprocess.TimeoutExpired as exc:
        # HATS-582: the venv build exceeded its (generous) window — almost
        # always a degraded host (offline mid-build, or a corrupted pip
        # cache refetching every dep with retry backoff). Degrade the venv
        # tier rather than ERROR-ing every dependent test: the shared venv is
        # now a single point of failure for ~17 files, so a stuck build must
        # degrade, not cascade.
        detail = getattr(exc, "stderr", None) or str(exc)
        if isinstance(detail, bytes):
            detail = detail.decode(errors="replace")
        venv_unavailable(
            "launcher venv build timed out (degraded host / corrupted pip "
            f"cache); detail tail:\n{detail[-400:]}"
        )
    except (_subprocess.CalledProcessError, RuntimeError) as exc:
        detail = getattr(exc, "stderr", None) or str(exc)
        venv_unavailable(
            "launcher venv build failed (likely offline / no warm pip cache); "
            f"detail tail:\n{detail[-400:]}"
        )


@pytest.fixture
def tmp_venv_project(tmp_path: Path, _shared_launcher_venv, repo_root: Path):
    """Function-scoped launcher-tier project on a session-shared venv.

    Each test gets a fresh project directory; the underlying
    ai-hats venv is built once per session (see
    :func:`_shared_launcher_venv`) and reached via the
    ``AI_HATS_VENV`` env knob, so tests can mutate their project
    freely without poisoning siblings across the session.

    The shared venv MUST NOT be mutated destructively — no
    ``rm -rf <venv>``, no ``pip uninstall``, no ``self bump`` to a
    different ai-hats version. Tests that need to break the venv
    should declare their own function-scoped builder instead.

    Returns a :class:`Project` whose ``ai_hats_binary`` is the
    sandboxed launcher (NOT the dev venv binary used by
    :func:`tmp_project`).
    """
    from _helpers.git import init_repo
    from _helpers.project import Project
    from _helpers.repo_src import build_src

    launcher, shared_venv = _shared_launcher_venv
    project_path = tmp_path / "project"
    project_path.mkdir()
    init_repo(project_path, branch="master")
    return Project(
        path=project_path,
        ai_hats_binary=launcher,
        env={
            # HATS-589: per-worker private build source (no-op on serial).
            ENV_REPO_URL: str(build_src(repo_root)),
            ENV_AI_HATS_VENV: str(shared_venv),
        },
    )


@pytest.fixture(scope="session")
def shared_launcher(_shared_launcher_venv, repo_root: Path, tmp_path_factory):
    """Session-scoped ``(launcher, env, shared_venv)`` for raw-subprocess tests.

    HATS-582: the read-only own-venv-builder e2e tests used to each build
    their own launcher venv — either in a module-scoped ``installed_launcher``
    fixture (~165s across 6 files in SETUP) or inline in the test body (~240s
    across ~11 task/wt/config files in CALL). All were audited READ-ONLY on
    the venv (HATS-574): their bump/migrate/task/wt ops target fresh
    ``tmp_path`` project dirs, never the venv. This fixture consolidates them
    onto the single session venv from :func:`_shared_launcher_venv`.

    Returns ``(launcher, env, shared_venv)`` — the exact shape the migrated
    tests' local fixtures returned, so test bodies keep their
    ``launcher, env, venv = ...`` unpacking and their raw ``subprocess``
    helpers.

    HATS-828: ``env`` is built via
    :func:`_helpers.env.launcher_subprocess_env` — a HERMETIC env, not a raw
    ``os.environ.copy()``. This fixture is **session-scoped**, so it captures
    ``os.environ`` BEFORE the function-scoped autouse scrubs
    (``_scrub_redirect_env`` / ``_isolate_ai_hats_user_home``) ever apply —
    meaning a raw copy would leak an inherited absolute ``PYTHONPATH=<repo>/src``
    (``wt exec`` / worktree-dev) and an unpinned ``AI_HATS_USER_HOME`` straight
    into every raw consumer's subprocess, hiding the built-in roles ("Role
    'assistant' not found"). The helper drops ``ENV_DENYLIST`` (incl.
    ``PYTHONPATH``) and pins an empty ``AI_HATS_USER_HOME``, so every raw
    consumer is isolated by construction. The WRAPPED ``installed_launcher``
    fixtures keep their own ``PYTHONPATH`` pop / ``HOME`` set as harmless
    defense-in-depth.

    The ``env`` dict is shared across the whole session — consumers MUST
    treat it as read-only and copy before mutating. The shared venv MUST NOT
    be mutated destructively; the no-mutation contract is guarded by
    :func:`test_wave1_venv_tier.test_shared_venv_reused_across_tests`.

    Deliberate long fixture contract — noqa: comment-length.
    """
    from _helpers.env import launcher_subprocess_env
    from _helpers.repo_src import build_src

    launcher, shared_venv = _shared_launcher_venv
    env = launcher_subprocess_env(
        os.environ,
        # HATS-589: per-worker private build source (no-op on serial).
        repo_url=build_src(repo_root),
        venv=shared_venv,
        launcher=launcher,
        user_home=tmp_path_factory.mktemp("shared-launcher-user-home"),
        # HATS-1682 T4: the grant is no longer a helper default, but ~16 raw
        # consumers (the `wt_merge_*` / `transition done` families) still merge
        # on this env. Dropping it here is a suite-wide change and belongs to a
        # decision, not to the slice that only made the knob visible.
        merge_ack=True,
    )
    return launcher, env, shared_venv


@pytest.fixture
def installed_launcher(shared_launcher):
    """Delegate to session-scoped shared_launcher (HATS-1497). Returns (launcher, env, shared_venv)."""
    return shared_launcher
