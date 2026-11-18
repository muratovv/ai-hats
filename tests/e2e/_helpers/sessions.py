"""Polling helpers for session-dir / artefact emergence in e2e tests.

Used by tests that drive ai-hats end-to-end and need to detect when a
new ``<ai_hats_dir>/sessions/runs/session_<id>/`` directory appears
after a subprocess exits — the canonical pattern for HITL + auto-retro
flows where the auditor subprocess detaches via ``Popen(..., start_new
_session=True)`` and the test cannot wait on its pid from outside the
parent process tree.

Discovery model:

1. Snapshot existing session_dir names BEFORE the action that may spawn
   new sessions (HITL run, reviewer subprocess).
2. After the action, poll ``runs_dir`` for entries not in the snapshot
   whose ``metrics.json`` matches a role filter.
3. Return the first matching :class:`Path` or raise :class:`TimeoutError`.

Reasoning: ``metrics.json["role"]`` is the production source of truth
for the role that drove a given session — no separate
``composition.snapshot.json`` exists on disk (verified at HATS-498
pre-freeze). ``metrics.json["composition"]`` holds the full structured
composition dict (role / traits / rules / skills / provenance) — also
used by tests via :func:`read_metrics`.

The runs-dir path follows the same convention as
``SessionsLayout.runs`` but is inlined here so the test
infrastructure doesn't import the production package.
"""

from __future__ import annotations

from ai_hats_core.layout import ProjectLayout

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING
from ai_hats_observe.artifacts import METRICS_JSON
from ai_hats.session_artifacts import RunMode

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ai_hats.surfaces import CompositionPlan, MaterializationPlan, Surface


def _runs_dir(project_root: Path) -> Path:
    """Canonical runs dir for a project root (``<ai_hats_dir>/sessions/runs``).

    Mirrors ``SessionsLayout.runs`` without importing the package
    so the e2e helpers stay self-contained.
    """
    return project_root / ".agent" / "ai-hats" / "sessions" / "runs"


@dataclass(frozen=True)
class SessionDirSnapshot:
    """Baseline of ``session_<id>/`` entries under ``runs_dir`` at a moment.

    Pass to :func:`wait_for_new_session_dir` so pre-existing sessions are
    excluded from the "did a new one appear" check.
    """

    runs_dir: Path
    existing_names: frozenset[str]


def snapshot_session_dirs(project_root: Path) -> SessionDirSnapshot:
    """Capture current ``session_<id>/`` names under ``runs_dir``.

    Returns an empty set if ``runs_dir`` doesn't yet exist (typical for
    a fresh ``tmp_venv_project`` before any ai-hats command has run).
    """
    runs = _runs_dir(project_root)
    if not runs.exists():
        return SessionDirSnapshot(runs_dir=runs, existing_names=frozenset())
    names = {p.name for p in runs.iterdir() if p.is_dir() and p.name.startswith("session_")}
    return SessionDirSnapshot(runs_dir=runs, existing_names=frozenset(names))


def read_metrics(session_dir: Path) -> dict:
    """Load ``session_dir/metrics.json`` and return the parsed dict.

    ``metrics["composition"]`` holds the structured composition snapshot
    (``role``, ``traits``, ``rules``, ``skills``, and a ``provenance``
    sub-dict mapping each entry to its source layer:
    ``"built-in" | "global" | "project"``).

    Raises :class:`FileNotFoundError` if the file doesn't exist —
    callers should typically reach this only AFTER
    :func:`wait_for_new_session_dir` returned (which requires metrics
    to be present).
    """
    return json.loads((session_dir / METRICS_JSON).read_text())


def wait_for_new_session_dir(
    snapshot: SessionDirSnapshot,
    *,
    role: str,
    exclude_dirs: frozenset[Path] = frozenset(),
    timeout: float = 60.0,
    interval: float = 0.5,
) -> Path:
    """Poll ``runs_dir`` for a new ``session_<id>/`` with matching role.

    Iterates current entries minus ``snapshot.existing_names`` and
    ``exclude_dirs``, reads ``metrics.json`` from each candidate, and
    returns the first one whose ``metrics["role"] == role``.

    ``metrics.json`` may not exist yet on a freshly-created session dir
    (the directory mkdir lands before the session's first write) —
    those candidates are skipped this round and retried on the next.

    Parameters
    ----------
    snapshot:
        Baseline captured by :func:`snapshot_session_dirs` BEFORE the
        action that may spawn the session.
    role:
        Exact-match filter on ``metrics["role"]``. e.g. ``"maintainer"``
        for an HITL session or ``"session-reviewer"`` for the auto-retro
        auditor subprocess.
    exclude_dirs:
        Concrete :class:`Path` objects of previously-discovered
        session_dirs to skip. Used to find the SECOND new session after
        the FIRST has already been resolved (e.g. Phase 4 excludes the
        Phase 3 HITL session).
    timeout, interval:
        Polling bounds in seconds.

    Returns
    -------
    Path
        Absolute Path of the matching session_dir.

    Raises
    ------
    TimeoutError
        If no matching dir appears within ``timeout``. The message
        enumerates observed candidates and why each was skipped, so
        the test failure includes enough context to debug without
        re-running.

    Deliberate long helper API contract — noqa: comment-length.
    """
    deadline = time.monotonic() + timeout
    observed: dict[str, str] = {}  # name → last-seen skip reason
    while time.monotonic() < deadline:
        if snapshot.runs_dir.exists():
            for entry in snapshot.runs_dir.iterdir():
                if not (entry.is_dir() and entry.name.startswith("session_")):
                    continue
                if entry.name in snapshot.existing_names:
                    continue
                if entry in exclude_dirs:
                    continue
                metrics_path = entry / METRICS_JSON
                if not metrics_path.exists():
                    observed[entry.name] = "no metrics.json yet"
                    continue
                try:
                    metrics = json.loads(metrics_path.read_text())
                except (json.JSONDecodeError, OSError) as e:
                    observed[entry.name] = f"metrics.json unreadable: {e}"
                    continue
                actual_role = metrics.get("role")
                if actual_role == role:
                    return entry
                observed[entry.name] = f"role={actual_role!r} != {role!r}"
        time.sleep(interval)
    obs_str = (
        "\n".join(f"  {name}: {reason}" for name, reason in observed.items())
        or "  (no new dirs appeared)"
    )
    raise TimeoutError(
        f"No new session_dir with role={role!r} appeared in "
        f"{snapshot.runs_dir} within {timeout:.1f}s.\n"
        f"Observed (excluding pre-snapshot + exclude_dirs):\n{obs_str}"
    )


def wait_for_file(
    path: Path,
    *,
    timeout: float = 60.0,
    interval: float = 0.5,
    min_size: int = 1,
) -> bytes:
    """Poll for a file to appear with at least ``min_size`` bytes.

    Returns the file's contents (bytes) once the size threshold is met.
    The function does NOT enforce read-stability across two consecutive
    polls — if your caller writes the file atomically (rename / fsync),
    a single read past ``min_size`` is enough; if not, the caller
    should re-read after a short delay.

    Raises :class:`TimeoutError` if the file never appears or stays
    below ``min_size`` within ``timeout``. The message includes the
    last observed size for debuggability.
    """
    deadline = time.monotonic() + timeout
    last_size = -1
    while time.monotonic() < deadline:
        if path.exists():
            try:
                data = path.read_bytes()
                if len(data) >= min_size:
                    return data
                last_size = len(data)
            except OSError:
                pass
        time.sleep(interval)
    raise TimeoutError(
        f"File {path} did not reach min_size={min_size} bytes within "
        f"{timeout:.1f}s. Last observed size: {last_size}."
    )


_LIBRARY_COPY: Path | None = None


def _inside_linked_worktree(path: Path) -> bool:
    for parent in (path, *path.parents):
        marker = parent / ".git"
        if marker.is_file():
            return True
        if marker.is_dir():
            return False
    return False


def _shipped_library_copy() -> Path:
    """One copy per process, outside every checkout. A worktree is not a legal root."""
    global _LIBRARY_COPY
    import shutil
    import tempfile

    if _LIBRARY_COPY is not None and _LIBRARY_COPY.is_dir():
        return _LIBRARY_COPY
    src = Path(__file__).resolve().parents[3] / "packages/ai-hats-library/src/ai_hats_library"
    dest = Path(tempfile.mkdtemp(prefix="ai-hats-lib-"))
    shutil.copytree(src, dest, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    _LIBRARY_COPY = dest
    return dest


def _prepare_check_resolution(env: dict[str, str], skills_dir: Path) -> None:
    """Plant safety-guard where the stand-in mirror is read, from a legal root.

    trait-agent binds a script. The mirror is otherwise empty, and a root inside
    a linked worktree is refused before the script can run.
    """
    import os
    import shutil

    repo = Path(__file__).resolve().parents[3]
    pinned = env.get("AI_HATS_LIBRARY_ROOT")
    root = Path(pinned) if pinned else repo / "packages/ai-hats-library/src/ai_hats_library"
    if _inside_linked_worktree(root):
        root = _shipped_library_copy()
        env["AI_HATS_LIBRARY_ROOT"] = str(root)
        os.environ["AI_HATS_LIBRARY_ROOT"] = str(root)
    guard = root / "core" / "skills" / "safety-guard"
    mirror = skills_dir / "safety-guard"
    mirror.parent.mkdir(parents=True, exist_ok=True)
    if mirror.exists():
        shutil.rmtree(mirror)
    shutil.copytree(guard, mirror)


def stand_in_session(
    env: dict[str, str],
    project: Path,
    session_id: str,
    *,
    role: str = "assistant",
    provider: str = "claude",
    skills_root: Path | str | None = None,
) -> dict[str, str]:
    """Make ``env`` look like a real session's, envelope included (HATS-1594).

    A bare ``AI_HATS_SESSION_ID`` is no longer a session: the gate channel reads
    the envelope beside it and refuses when it is missing, because in production
    only ``launch_env`` writes that variable and it always writes both.
    A test that sets the id alone is therefore standing in for a session no
    launch produces, and gets refused for exactly the right reason.

    ``skills_root`` defaults to the session skills dir. safety-guard is planted
    there: a stand-in that leaves the mirror empty cannot resolve a bound check.
    """  # comment-length: allow — why setting the id alone stopped working
    from ai_hats.env import ENV_HOOK_SOCKET
    from ai_hats.session_identity import SessionIdentity

    # A stand-in session inherits no OTHER session's resident dispatcher: in
    # production the address is derived from the session's own cache dir, so an
    # ambient one aims the fixture's gates at the live session that launched it.
    env.pop(ENV_HOOK_SOCKET, None)
    session_dir = project / ".agent" / "ai-hats" / "sessions" / "runs" / session_id
    skills_dir = Path(skills_root) if skills_root is not None else session_dir / "skills"
    _prepare_check_resolution(env, skills_dir)
    identity = SessionIdentity(
        id=session_id,
        role=role,
        provider=provider,
        project_dir=project,
        session_dir=session_dir,
        skills_root=str(skills_dir),
        # The consent store lives under it (HATS-1735). Through the production
        # function, never spelled here — a hand-built path in a fixture is the
        # copy the published field exists to prevent.
        session_cache_dir=str(ProjectLayout.at(project).cache.session(session_id)),
    )
    env.update(identity.to_env())
    # to_env does not publish the cache dir. Keep one the caller already pinned.
    env.setdefault("AI_HATS_SESSION_CACHE_DIR", identity.session_cache_dir)
    _write_role_materialization(session_dir, project, role)
    return env


def composition_for(project: Path, role: str) -> CompositionPlan:
    """``role`` composed in ``project``, as the plan's composition half."""
    from ai_hats.composition_seam import build_preview_payload

    plan = build_preview_payload(project, role=role).plan
    if plan is None:
        raise RuntimeError(f"no plan for {role}")
    return plan


def build_session(
    project: Path,
    composition: CompositionPlan,
    surface: Surface,
    session_id: str,
    *,
    run_mode: RunMode = RunMode.HITL,
    environ: Mapping[str, str] | None = None,
    middleware: bool = False,
) -> MaterializationPlan:
    """Plan and apply one session under ``project``'s cache, the way the runners
    do (ADR-0036 D2–D3); the plan comes back for its root, env and launch args.

    ``middleware`` adds the role's command consent layer, which resolves the
    wrapped commands on ``environ``'s PATH — the caller's environment, so a
    test's shims and home redirects are what the host probe sees.
    """
    from ai_hats.session_artifacts import SessionPolicy
    from ai_hats.session_plan import plan_session, probe_host
    from ai_hats.surfaces import apply

    layout = ProjectLayout.at(project)
    host = probe_host(environ, surface=surface)
    given = dict(
        run_mode=run_mode,
        policy=SessionPolicy(),
        root=layout.cache.session(session_id),
        layout=layout,
    )
    if middleware:
        plan = plan_session(composition, surface, host=host, **given)
    else:
        plan = surface.plan(composition, host=host, **given)
    apply(plan)
    return plan


def stand_in_wrapped_session(
    env: dict[str, str],
    project: Path,
    session_id: str,
    *,
    role: str = "assistant",
    provider: str = "claude",
) -> dict[str, str]:
    """Build a stand-in HITL session with the production command middleware."""
    from ai_hats.consent_wrapper import plan_consent
    from ai_hats.session_artifacts import SessionPolicy
    from ai_hats.session_plan import probe_host
    from ai_hats.surface_registry import get_surface
    from ai_hats.surfaces import apply

    stand_in_session(env, project, session_id, role=role, provider=provider)
    layout = ProjectLayout.at(project)
    surface = get_surface(provider)
    host = probe_host(env, surface=surface)
    bare = surface.plan(
        composition_for(project, role),
        run_mode=RunMode.HITL,
        policy=SessionPolicy(),
        root=layout.cache.session(session_id),
        layout=layout,
        host=host,
    )
    armed = plan_consent(bare, surface, layout, host)
    apply(armed)
    # Only the middleware's own additions: a stand-in carries no surface env.
    env.update({k: v for k, v in armed.env.items() if bare.env.get(k) != v})
    return env


def consent_rows(project: Path, role: str, provider: str | None = None) -> list[dict]:
    """The consent rows a real launch writes: the plan's ``consent_gate`` hooks
    through the ONE writer of that shape (``session_record`` uses the same) —
    a hand-rolled copy would let a fixture and the guard drift into a GREEN
    e2e over a question nobody asks (HATS-1719)."""
    from ai_hats.composition_seam import build_composition_payload
    from ai_hats.consent_wrapper import CONSENT_APP
    from ai_hats.session_report import consent_row

    plan = build_composition_payload(project, role_override=role, provider_name=provider).plan
    return [consent_row(h) for h in plan.hooks.external if h.app == CONSENT_APP]


def _write_role_materialization(session_dir: Path, project: Path, role: str) -> None:
    """The envelope's on-disk half, as a real launch writes it (HATS-1682).

    The consent declaration is a role property and reaches the PreToolUse guard
    through this file, so a stand-in session that omits it stands in for one no
    launch produces — and the guard asks nothing, for the wrong reason.
    """
    session_dir.mkdir(parents=True, exist_ok=True)
    (session_dir / "role_materialization.json").write_text(
        json.dumps({"role": role, "checks": [], "consent": consent_rows(project, role)}),
        encoding="utf-8",
    )
